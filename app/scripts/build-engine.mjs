import { access, cp, mkdir, readdir, readFile } from 'node:fs/promises'
import { constants } from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { buildTesseract, checkBundledTesseract, pinModule, pinProgram } from './build-tesseract.mjs'

// The standard release never ships OpenCV: its wheels bundle LGPL FFmpeg. Exclusion and the
// post-build scan are unconditional; `--no-opencv` / WPT_NO_OPENCV=1 are still accepted from
// older scripts but no longer change anything.
const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repoDir = path.resolve(appDir, '..')
const engineDir = path.join(repoDir, 'engine')
const buildRoot = path.join(appDir, 'build', 'engine-pyinstaller')
const distRoot = path.join(appDir, 'build', 'engine-sidecar')
const entry = path.join(engineDir, 'workpaper_sidecar.py')
const python =
  process.env.WPT_BUILD_PYTHON ||
  (process.platform === 'win32'
    ? path.join(engineDir, '.venv', 'Scripts', 'python.exe')
    : path.join(engineDir, '.venv', 'bin', 'python'))

async function walkFiles(dir) {
  const out = []
  const entries = await readdir(dir, { withFileTypes: true })
  for (const ent of entries) {
    const full = path.join(dir, ent.name)
    if (ent.isDirectory()) out.push(...(await walkFiles(full)))
    else out.push(full)
  }
  return out
}

function run(executable, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(executable, args, {
      cwd: options.cwd ?? repoDir,
      env: options.env ?? process.env,
      stdio: options.input === undefined ? 'inherit' : ['pipe', 'pipe', 'pipe']
    })
    let stdout = ''
    let stderr = ''
    if (options.input !== undefined) {
      child.stdout.setEncoding('utf8')
      child.stderr.setEncoding('utf8')
      child.stdout.on('data', (chunk) => (stdout += chunk))
      child.stderr.on('data', (chunk) => (stderr += chunk))
      child.stdin.end(options.input)
    }
    child.once('error', reject)
    child.once('close', (code) => {
      if (code === 0) resolve({ stdout, stderr })
      else reject(new Error(`${path.basename(executable)} exited ${code}${stderr ? `: ${stderr.trim()}` : ''}`))
    })
  })
}

await access(python, constants.X_OK).catch(() => {
  throw new Error(
    `Packaging Python is missing at ${python}. Install engine/requirements.lock and engine/requirements-build.lock with --require-hashes, or set WPT_BUILD_PYTHON.`
  )
})
const provenance = await run(
  python,
  [
    '-c',
    'import json,platform,sys; print(json.dumps({"executable":sys.executable,"base_prefix":sys.base_prefix,"version":platform.python_version()}))'
  ],
  { input: '' }
)
const pythonInfo = JSON.parse(provenance.stdout)
// Edit a copy can replace a glyph absent from an embedded Vera subset by
// loading ReportLab's complete Vera face. PyInstaller does not discover this
// runtime file read from an import alone, so include that font and its
// accompanying Bitstream Vera redistribution notice.
const veraLookup = await run(
  python,
  ['-c', 'from pathlib import Path; import reportlab; print(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")'],
  { input: '' }
)
const veraFont = veraLookup.stdout.trim()
const veraBoldFont = path.join(path.dirname(veraFont), 'VeraBd.ttf')
const veraObliqueFont = path.join(path.dirname(veraFont), 'VeraIt.ttf')
const veraBoldObliqueFont = path.join(path.dirname(veraFont), 'VeraBI.ttf')
const veraLicense = path.join(path.dirname(veraFont), 'bitstream-vera-license.txt')
await access(veraFont, constants.R_OK)
await access(veraBoldFont, constants.R_OK)
await access(veraObliqueFont, constants.R_OK)
await access(veraBoldObliqueFont, constants.R_OK)
await access(veraLicense, constants.R_OK)
// Edit a copy and the native editor verify Liberation Sans glyphs against full reference faces,
// and revision reports embed LiberationSans Bold. Bundle the exact pdfjs-dist files and their
// license where the frozen engine looks for them.
const liberationDir = path.join(appDir, 'node_modules', 'pdfjs-dist', 'standard_fonts')
const liberationAssets = [
  'LiberationSans-Regular.ttf',
  'LiberationSans-Bold.ttf',
  'LiberationSans-Italic.ttf',
  'LiberationSans-BoldItalic.ttf',
  'LICENSE_LIBERATION'
].map((name) => path.join(liberationDir, name))
const liberationDest = path.join('workpaper_engine', 'reference_fonts')
for (const file of liberationAssets) {
  await access(file, constants.R_OK).catch(() => {
    throw new Error(`Edit a copy / revision report font asset is missing at ${file}. Run npm ci in app/ first.`)
  })
}
console.log(
  `Packaging Python ${pythonInfo.version}: ${pythonInfo.executable} (base ${pythonInfo.base_prefix}) [OpenCV/FFmpeg excluded]`
)
if (
  process.env.WPT_SIGNED_RELEASE === 'true' &&
  /(?:^|[\\/])(?:anaconda|miniconda|conda)(?:\d*)?(?:[\\/]|$)/i.test(String(pythonInfo.base_prefix))
) {
  throw new Error(
    'Refusing a signed release from a Conda-derived Python. Use a clean python.org/setup-python 3.12 environment so the frozen runtime has controlled provenance.'
  )
}
await mkdir(buildRoot, { recursive: true })
await mkdir(distRoot, { recursive: true })

// Windows has no text reader of its own that the engine can use, so the app
// brings one. macOS reads scans with Apple Vision. It is built before the engine,
// which has to know exactly which program it may run.
const tesseract = process.platform === 'win32' ? await buildTesseract() : null
const pinDir = path.join(appDir, 'build', 'tesseract-pin')
const tesseractDigest = tesseract ? await pinProgram(tesseract, pinDir) : null

const pyInstallerArgs = [
  '-m',
  'PyInstaller',
  '--noconfirm',
  '--clean',
  '--onedir',
  '--noupx',
  '--name',
  'workpaper-engine',
  '--add-data',
  `${veraFont}${path.delimiter}reportlab/fonts`,
  '--add-data',
  `${veraBoldFont}${path.delimiter}reportlab/fonts`,
  '--add-data',
  `${veraObliqueFont}${path.delimiter}reportlab/fonts`,
  '--add-data',
  `${veraBoldObliqueFont}${path.delimiter}reportlab/fonts`,
  '--add-data',
  `${veraLicense}${path.delimiter}reportlab/fonts`,
  ...liberationAssets.flatMap((source) => ['--add-data', `${source}${path.delimiter}${liberationDest}`]),
  // Document Intelligence reads these packages' bundled data at runtime: the python-docx and
  // python-pptx default templates and pdfminer's CMaps (used by pdfplumber).
  '--collect-data',
  'docx',
  '--collect-data',
  'pptx',
  '--collect-data',
  'pdfminer',
  '--exclude-module', 'cv2', '--exclude-module', 'opencv_python_headless',
  '--paths',
  engineDir,
  ...(tesseract ? ['--paths', pinDir, '--hidden-import', pinModule] : []),
  '--distpath',
  distRoot,
  '--workpath',
  buildRoot,
  '--specpath',
  buildRoot,
  entry
]

await run(python, pyInstallerArgs, {
  cwd: engineDir,
  env: {
    ...process.env,
    // PyInstaller otherwise writes to ~/Library/Application Support on macOS,
    // making builds depend on mutable user state and awkward to sandbox in CI.
    PYINSTALLER_CONFIG_DIR: path.join(appDir, 'build', 'pyinstaller-cache')
  }
})

const sidecarDir = path.join(distRoot, 'workpaper-engine')

if (tesseract) {
  const bundledTesseract = path.join(sidecarDir, 'tesseract')
  await cp(tesseract, bundledTesseract, { recursive: true })
  await checkBundledTesseract(bundledTesseract)
  if ((await pinProgram(bundledTesseract, pinDir)) !== tesseractDigest) {
    throw new Error('Bundled Tesseract is not the program the engine was frozen with')
  }
}

// Everything that ships is in place from here on, so the checks below see all of it.
const bundled = (await walkFiles(sidecarDir)).map((f) => path.relative(sidecarDir, f))
const forbidden = /(?:^|[\\/])(?:cv2|opencv|libavcodec|libavformat|libavutil|libswscale|libswresample)/i
const hits = bundled.filter((f) => forbidden.test(f))
if (hits.length > 0) {
  throw new Error(`Release sidecar leaked OpenCV/FFmpeg binaries: ${hits.slice(0, 5).join(', ')}`)
}
console.log(`Verified sidecar contains zero OpenCV/FFmpeg binaries (${bundled.length} files scanned).`)

const requiredData = [
  ['reportlab Vera font', /(?:^|[\\/])reportlab[\\/]fonts[\\/]Vera\.ttf$/],
  ['python-docx default template', /(?:^|[\\/])docx[\\/]templates[\\/]default\.docx$/],
  ['python-pptx default template', /(?:^|[\\/])pptx[\\/]templates[\\/]default\.pptx$/],
  ['pdfminer CMaps', /(?:^|[\\/])pdfminer[\\/]cmap[\\/][^\\/]+$/]
]
const missingData = requiredData.filter(([, pattern]) => !bundled.some((f) => pattern.test(f))).map(([label]) => label)
if (missingData.length > 0) {
  throw new Error(`Frozen sidecar is missing production engine data: ${missingData.join(', ')}`)
}
// Every reference asset must occur once at the expected location and match its source bytes.
for (const source of liberationAssets) {
  const name = path.basename(source)
  const suffix = path.join(liberationDest, name)
  const copies = bundled.filter((f) => path.basename(f).toLowerCase() === name.toLowerCase())
  if (copies.length !== 1) {
    throw new Error(`Frozen sidecar must contain exactly one ${suffix}, found ${copies.length}`)
  }
  if (copies[0] !== suffix && !copies[0].endsWith(`${path.sep}${suffix}`)) {
    throw new Error(`Frozen sidecar ${copies[0]} must be under ${liberationDest}`)
  }
  const [expected, actual] = await Promise.all([readFile(source), readFile(path.join(sidecarDir, copies[0]))])
  if (!expected.equals(actual)) {
    throw new Error(`Frozen sidecar ${copies[0]} differs from ${source}`)
  }
}

const executable = path.join(
  sidecarDir,
  process.platform === 'win32' ? 'workpaper-engine.exe' : 'workpaper-engine'
)
await access(executable, constants.X_OK)
const ping = await run(executable, [], { input: `${JSON.stringify({ cmd: 'ping' })}\n` })
const result = JSON.parse(ping.stdout)
if (result.ok !== true || result.engine !== 'workpaper_engine') {
  throw new Error(`Frozen sidecar failed its protocol check: ${ping.stdout.trim()}`)
}
// Importing the Document Intelligence tool table loads every production DI module and its
// third-party dependencies, so a module PyInstaller missed fails here rather than in the field.
const listed = await run(executable, [], { input: `${JSON.stringify({ cmd: 'docintel_list_tools' })}\n` })
const tools = JSON.parse(listed.stdout)
if (tools.ok !== true || !Array.isArray(tools.result?.tools) || tools.result.tools.length === 0) {
  throw new Error(`Frozen sidecar failed its Document Intelligence check: ${listed.stdout.trim().slice(0, 500)}`)
}
console.log(`Frozen engine ready: ${executable} (${result.version})`)
