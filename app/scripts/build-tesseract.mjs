// Builds the Tesseract that ships inside the Windows app, from pinned sources.
//
// Built rather than repackaged: the usual Windows binaries carry about fifty
// DLLs, including network and archive libraries. The engine only ever hands
// Tesseract a PNG, so this one links zlib, libpng and Leptonica and nothing
// else. It has no code that can open a URL.
//
//   node scripts/build-tesseract.mjs    -> build/tesseract/
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { cp, mkdir, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptPath = fileURLToPath(import.meta.url)
const appDir = path.resolve(path.dirname(scriptPath), '..')
const pinsPath = path.join(appDir, 'scripts', 'lib', 'tesseract-sources.json')
const work = path.join(appDir, 'build', 'tesseract-work')
const out = path.join(appDir, 'build', 'tesseract')
// Tesseract opens files by their narrow names. Without this, Windows would turn a
// folder such as C:\Users\Łukasz into one that does not exist.
const utf8Manifest = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly manifestVersion="1.0" xmlns="urn:schemas-microsoft-com:asm.v1">
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">UTF-8</activeCodePage>
    </windowsSettings>
  </application>
</assembly>
`
const windows = process.platform === 'win32'
const exeName = windows ? 'tesseract.exe' : 'tesseract'
export const pinModule = 'workpaper_tesseract_pin'
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex')

function run(command, args, options = {}) {
  const done = spawnSync(command, args, { stdio: 'inherit', ...options })
  if (done.error) throw done.error
  if (done.status !== 0) {
    const detail = done.stderr ? `: ${String(done.stderr).trim()}` : ''
    throw new Error(`${path.basename(command)} ${args[0]} exited ${done.status}${detail}`)
  }
  return done
}

// Every byte is checked against the pinned hash before it is unpacked or
// shipped. A site that is down is passed over for the next one. A site that
// serves something else stops the build, because someone has to find out why.
export async function fetchPinned(pin) {
  const failures = []
  for (const url of pin.urls) {
    let bytes
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(180_000) })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      bytes = Buffer.from(await response.arrayBuffer())
    } catch (error) {
      failures.push(`${url}: ${error.message}`)
      continue
    }
    const actual = sha256(bytes)
    if (actual !== pin.sha256) {
      throw new Error(`${url} did not serve the pinned ${pin.name} ${pin.version}: SHA-256 is ${actual}, expected ${pin.sha256}`)
    }
    return bytes
  }
  throw new Error(`Could not fetch ${pin.name} ${pin.version}\n  ${failures.join('\n  ')}`)
}

async function unpack(pin, bytes) {
  const extension = pin.urls[0].endsWith('.xz') ? 'tar.xz' : 'tar.gz'
  const archive = path.join(work, `${pin.name}.${extension}`)
  const dir = path.join(work, pin.name)
  await writeFile(archive, bytes)
  await mkdir(dir, { recursive: true })
  // Windows' own tar, by full path: the GNU tar Git puts on PATH reads "C:" as a host name.
  const tar = windows ? path.join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'tar.exe') : 'tar'
  run(tar, ['-xf', archive, '-C', dir, '--strip-components=1'])
  return dir
}

function cmake(source, name, prefix, options) {
  const build = path.join(work, `${name}-build`)
  run('cmake', [
    '-S', source,
    '-B', build,
    ...(windows ? ['-A', 'x64'] : []),
    '-DCMAKE_BUILD_TYPE=Release',
    `-DCMAKE_INSTALL_PREFIX=${prefix}`,
    `-DCMAKE_PREFIX_PATH=${prefix}`,
    '-DBUILD_SHARED_LIBS=OFF',
    // The C runtime goes inside the program, so a PC needs no Visual C++ install.
    '-DCMAKE_POLICY_DEFAULT_CMP0091=NEW',
    '-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded',
    ...options
  ])
  run('cmake', ['--build', build, '--config', 'Release', '--parallel', String(os.availableParallelism())])
  run('cmake', ['--install', build, '--config', 'Release'])
}

async function staticLibrary(prefix, pattern) {
  const dir = path.join(prefix, 'lib')
  const found = (await readdir(dir)).filter((name) => pattern.test(name))
  if (found.length !== 1) throw new Error(`Expected one library matching ${pattern} in ${dir}, found: ${found}`)
  return path.join(dir, found[0])
}

/** Run the built program with no other Tesseract or library folder reachable. */
function ask(folder, args) {
  const root = process.env.SystemRoot ?? 'C:\\Windows'
  const env = windows ? { SystemRoot: root, PATH: path.join(root, 'System32') } : { PATH: '/usr/bin:/bin' }
  env.TESSDATA_PREFIX = path.join(folder, 'tessdata')
  const done = run(path.join(folder, exeName), args, { env, stdio: 'pipe', encoding: 'utf8' })
  return `${done.stdout}\n${done.stderr}`
}

/** Exactly the files the recipe makes. Anything else in the folder came from somewhere unknown. */
export async function checkFiles(folder, pins) {
  const expected = [exeName, 'sources.json', 'tessdata/configs/tsv',
    ...pins.data.map((pin) => `tessdata/${pin.name}`), ...pins.sources.map((pin) => `licenses/${pin.name}.txt`)].sort()
  const actual = (await readdir(folder, { recursive: true, withFileTypes: true }))
    .filter((entry) => !entry.isDirectory())
    .map((entry) => path.relative(folder, path.join(entry.parentPath, entry.name)).split(path.sep).join('/')).sort()
  const extra = actual.filter((name) => !expected.includes(name))
  const missing = expected.filter((name) => !actual.includes(name))
  if (extra.length) throw new Error(`Bundled Tesseract has files it should not: ${extra.join(', ')}`)
  if (missing.length) throw new Error(`Bundled Tesseract is missing files: ${missing.join(', ')}`)
}

/** The frozen engine carries this module and runs no other program than the one it names. */
export async function pinProgram(folder, modules) {
  const digest = sha256(await readFile(path.join(folder, exeName)))
  await mkdir(modules, { recursive: true })
  await writeFile(path.join(modules, `${pinModule}.py`), `PROGRAM_SHA256 = "${digest}"\n`)
  return digest
}

export async function checkBundledTesseract(folder) {
  const pins = JSON.parse(await readFile(pinsPath, 'utf8'))
  await checkFiles(folder, pins)
  const version = pins.sources.find((pin) => pin.name === 'tesseract').version
  const about = ask(folder, ['--version'])
  if (!about.includes(`tesseract ${version}`) && !about.includes(`tesseract v${version}`)) {
    throw new Error(`Bundled Tesseract is not ${version}: ${about.trim()}`)
  }
  if (/libcurl|libarchive/i.test(about)) throw new Error(`Bundled Tesseract has network or archive code: ${about.trim()}`)
  const languages = ask(folder, ['--list-langs'])
  for (const language of ['eng', 'osd']) {
    if (!new RegExp(`^${language}\\s*$`, 'm').test(languages)) {
      throw new Error(`Bundled Tesseract cannot load ${language}: ${languages.trim()}`)
    }
  }
  for (const pin of pins.data) {
    const actual = sha256(await readFile(path.join(folder, 'tessdata', pin.name)))
    if (actual !== pin.sha256) throw new Error(`Bundled ${pin.name} does not match its pinned hash`)
  }
  if (windows) {
    const needs = (await readFile(path.join(folder, exeName))).toString('latin1')
    const dll = needs.match(/(?:VCRUNTIME|MSVCP|VCOMP)\d+[_\d]*\.dll/i)
    if (dll) throw new Error(`Bundled Tesseract needs ${dll[0]}, which a clean PC may not have`)
  }
  return version
}

export async function buildTesseract() {
  const pinsText = await readFile(pinsPath, 'utf8')
  // Same pins and same recipe: the last build still stands.
  const recipe = sha256(Buffer.concat([Buffer.from(pinsText), await readFile(scriptPath)]))
  const stampPath = path.join(work, 'recipe.txt')
  if ((await readFile(stampPath, 'utf8').catch(() => '')) === recipe) {
    const version = await checkBundledTesseract(out).catch(() => null)
    if (version) {
      console.log(`Bundled Tesseract ${version} is already built: ${out}`)
      return out
    }
  }

  const pins = JSON.parse(pinsText)
  await rm(work, { recursive: true, force: true })
  await rm(out, { recursive: true, force: true })
  await mkdir(work, { recursive: true })
  const prefix = path.join(work, 'prefix')
  const source = {}
  for (const pin of pins.sources) source[pin.name] = await unpack(pin, await fetchPinned(pin))

  cmake(source.zlib, 'zlib', prefix, ['-DZLIB_BUILD_SHARED=OFF', '-DZLIB_BUILD_TESTING=OFF'])
  const zlib = [
    `-DZLIB_LIBRARY=${await staticLibrary(prefix, /^(?:lib)?z\w*\.(?:lib|a)$/i)}`,
    `-DZLIB_INCLUDE_DIR=${path.join(prefix, 'include')}`
  ]
  cmake(source.libpng, 'libpng', prefix, [
    ...zlib,
    '-DPNG_SHARED=OFF',
    '-DPNG_FRAMEWORK=OFF',
    '-DPNG_TESTS=OFF',
    '-DPNG_TOOLS=OFF'
  ])
  cmake(source.leptonica, 'leptonica', prefix, [
    ...zlib,
    `-DPNG_LIBRARY=${await staticLibrary(prefix, /^libpng16\w*\.(?:lib|a)$/i)}`,
    `-DPNG_PNG_INCLUDE_DIR=${path.join(prefix, 'include')}`,
    '-DSW_BUILD=OFF',
    '-DSTRICT_CONF=ON',
    ...['GIF', 'JPEG', 'TIFF', 'WEBP', 'OPENJPEG'].map((kind) => `-DENABLE_${kind}=OFF`)
  ])
  const manifest = path.join(work, 'utf8.manifest')
  await writeFile(manifest, utf8Manifest)
  // The legacy engine stays in: page orientation detection needs it.
  cmake(source.tesseract, 'tesseract', prefix, [
    `-DLeptonica_DIR=${path.join(prefix, 'lib', 'cmake', 'leptonica')}`,
    '-DWIN32_MT_BUILD=ON',
    ...(windows ? [`-DCMAKE_EXE_LINKER_FLAGS=/MANIFEST:EMBED /MANIFESTINPUT:${manifest.replaceAll('\\', '/')}`] : []),
    '-DBUILD_TRAINING_TOOLS=OFF',
    '-DGRAPHICS_DISABLED=ON',
    '-DENABLE_CCACHE=OFF',
    ...['TIFF', 'ARCHIVE', 'CURL'].map((kind) => `-DDISABLE_${kind}=ON`)
  ])

  await mkdir(path.join(out, 'tessdata', 'configs'), { recursive: true })
  await mkdir(path.join(out, 'licenses'), { recursive: true })
  await cp(path.join(prefix, 'bin', exeName), path.join(out, exeName))
  await cp(path.join(source.tesseract, 'tessdata', 'configs', 'tsv'), path.join(out, 'tessdata', 'configs', 'tsv'))
  for (const pin of pins.data) await writeFile(path.join(out, 'tessdata', pin.name), await fetchPinned(pin))
  for (const pin of pins.sources) {
    await cp(path.join(source[pin.name], pin.licenseFile), path.join(out, 'licenses', `${pin.name}.txt`))
  }
  await writeFile(path.join(out, 'sources.json'), pinsText)

  const version = await checkBundledTesseract(out)
  const foreign = path.join(work, 'Łukasz 山田', 'tesseract')
  await cp(out, foreign, { recursive: true })
  await checkBundledTesseract(foreign)
  await writeFile(stampPath, recipe)
  console.log(`Bundled Tesseract ${version} ready: ${out}`)
  return out
}

if (process.argv[1] && path.resolve(process.argv[1]) === scriptPath) await buildTesseract()
