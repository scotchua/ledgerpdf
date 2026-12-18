// Packaging contract for the Edit a copy / native editor LiberationSans reference faces.
//
// The frozen engine reads its reference fonts from <bundle root>/workpaper_engine/reference_fonts
// (native_editor/fonts.py, edit_copy_glyphs.py). build-engine.mjs imports this module so the
// PyInstaller --add-data list, the source preflight and the post-build hash check all come from
// one list of files.
//
// Run directly for a headless regression (no Python, PyInstaller, GUI or network):
//   node scripts/verify-engine-reference-fonts.mjs
// Or verify an already built sidecar against the pdfjs-dist sources:
//   node scripts/verify-engine-reference-fonts.mjs --sidecar build/engine-sidecar/workpaper-engine
import { access, mkdir, mkdtemp, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { constants, realpathSync } from 'node:fs'
import { createHash } from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const REFERENCE_FONT_DEST = 'workpaper_engine/reference_fonts'
export const REFERENCE_FONT_FILES = Object.freeze([
  'LiberationSans-Regular.ttf',
  'LiberationSans-Bold.ttf',
  'LiberationSans-Italic.ttf',
  'LiberationSans-BoldItalic.ttf'
])
export const REFERENCE_FONT_LICENSE = 'LICENSE_LIBERATION'
export const REFERENCE_FONT_ASSETS = Object.freeze([...REFERENCE_FONT_FILES, REFERENCE_FONT_LICENSE])

// sfnt version tags accepted for a TrueType face: 0x00010000 and 'true'.
const TRUETYPE_TAGS = new Set(['00010000', '74727565'])

const scriptPath = fileURLToPath(import.meta.url)
const appDir = path.resolve(path.dirname(scriptPath), '..')

export function defaultStandardFontsDir(root = appDir) {
  return path.join(root, 'node_modules', 'pdfjs-dist', 'standard_fonts')
}

export function referenceFontSources(standardFontsDir) {
  return REFERENCE_FONT_ASSETS.map((name) => path.join(standardFontsDir, name))
}

function assertCompleteSourceList(sources) {
  const names = sources.map((s) => path.basename(s))
  const absent = REFERENCE_FONT_ASSETS.filter((name) => !names.includes(name))
  const extra = names.filter((name) => !REFERENCE_FONT_ASSETS.includes(name))
  const duplicated = names.filter((name, i) => names.indexOf(name) !== i)
  if (absent.length || extra.length || duplicated.length) {
    throw new Error(
      `Reference font source list must name each of ${REFERENCE_FONT_ASSETS.join(', ')} exactly once` +
        ` (absent: ${absent.join(', ') || 'none'}; unexpected: ${extra.join(', ') || 'none'};` +
        ` duplicated: ${duplicated.join(', ') || 'none'})`
    )
  }
}

// Every face and the license must be readable before PyInstaller runs, and each .ttf must be a
// real TrueType file (not an empty placeholder or an LFS pointer).
export async function requireReferenceSources(sources) {
  assertCompleteSourceList(sources)
  const missing = []
  for (const file of sources) {
    try {
      await access(file, constants.R_OK)
    } catch {
      missing.push(file)
      continue
    }
    if (file.endsWith('.ttf')) {
      const tag = (await readFile(file)).subarray(0, 4).toString('hex')
      if (!TRUETYPE_TAGS.has(tag)) {
        throw new Error(`Edit a copy reference font at ${file} is not a TrueType font (sfnt tag ${tag || 'empty'}).`)
      }
    }
  }
  if (missing.length > 0) {
    throw new Error(`Edit a copy reference font asset is missing at ${missing.join(', ')}. Run npm ci in app/ first.`)
  }
}

export function referenceFontAddDataArgs(sources, delimiter = path.delimiter) {
  assertCompleteSourceList(sources)
  return sources.flatMap((source) => ['--add-data', `${source}${delimiter}${REFERENCE_FONT_DEST}`])
}

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function assetLabel(name) {
  return name === REFERENCE_FONT_LICENSE
    ? 'Edit a copy Liberation license'
    : `Edit a copy ${name.replace(/\.ttf$/, '')} reference`
}

// [label, pattern] entries in the shape of build-engine.mjs requiredData. Patterns accept either
// path separator so the same entries hold for macOS, Linux and Windows listings.
export function referenceFontRequiredData() {
  const dest = REFERENCE_FONT_DEST.split('/').map(escapeRegExp).join('[\\\\/]')
  return REFERENCE_FONT_ASSETS.map((name) => [
    assetLabel(name),
    new RegExp(`(?:^|[\\\\/])${dest}[\\\\/]${escapeRegExp(name)}$`)
  ])
}

function splitRelative(rel) {
  return rel.split(/[\\/]+/).filter(Boolean)
}

function sha256(buffer) {
  return createHash('sha256').update(buffer).digest('hex')
}

// Checks the frozen sidecar listing (paths relative to sidecarDir, either separator) holds exactly
// one copy of every reference asset, nothing else in reference_fonts, and that every packaged file
// is byte-for-byte (SHA-256 and length) the pdfjs-dist source it was copied from. All problems are
// collected and reported together.
export async function verifyPackagedReferenceFonts({ sidecarDir, bundled, sources }) {
  assertCompleteSourceList(sources)
  const destParts = REFERENCE_FONT_DEST.split('/')
  const byName = new Map()
  for (const rel of bundled) {
    const parts = splitRelative(rel)
    if (parts.length <= destParts.length) continue
    const parent = parts.slice(-destParts.length - 1, -1)
    if (!parent.every((part, i) => part === destParts[i])) continue
    const name = parts[parts.length - 1]
    if (!byName.has(name)) byName.set(name, [])
    byName.get(name).push(parts)
  }

  const problems = []
  const verified = []
  for (const source of sources) {
    const name = path.basename(source)
    const suffix = `${REFERENCE_FONT_DEST}/${name}`
    const copies = byName.get(name) ?? []
    if (copies.length !== 1) {
      problems.push(`Frozen sidecar must contain exactly one ${suffix}, found ${copies.length}`)
      continue
    }
    const packagedRel = copies[0].join('/')
    const packagedPath = path.join(sidecarDir, ...copies[0])
    let expected
    let actual
    try {
      ;[expected, actual] = await Promise.all([readFile(source), readFile(packagedPath)])
    } catch (error) {
      problems.push(`Could not read ${suffix} for hash check: ${error.message}`)
      continue
    }
    const expectedHash = sha256(expected)
    const actualHash = sha256(actual)
    if (expectedHash !== actualHash || !expected.equals(actual)) {
      problems.push(
        `Frozen sidecar ${packagedRel} differs from ${source} (sha256 ${actualHash}, expected ${expectedHash})`
      )
      continue
    }
    verified.push({ name, path: packagedRel, bytes: actual.length, sha256: actualHash })
  }
  const unexpected = [...byName.keys()].filter((name) => !REFERENCE_FONT_ASSETS.includes(name)).sort()
  if (unexpected.length > 0) {
    problems.push(`Frozen sidecar ${REFERENCE_FONT_DEST} holds unexpected files: ${unexpected.join(', ')}`)
  }
  if (problems.length > 0) {
    throw new Error(`Frozen sidecar reference fonts failed verification:\n  ${problems.join('\n  ')}`)
  }
  return verified
}

async function walkFiles(dir) {
  const out = []
  for (const ent of await readdir(dir, { withFileTypes: true })) {
    const full = path.join(dir, ent.name)
    if (ent.isDirectory()) out.push(...(await walkFiles(full)))
    else out.push(full)
  }
  return out
}

export async function verifySidecarDirectory(sidecarDir, standardFontsDir = defaultStandardFontsDir()) {
  const sources = referenceFontSources(standardFontsDir)
  await requireReferenceSources(sources)
  const bundled = (await walkFiles(sidecarDir)).map((f) => path.relative(sidecarDir, f))
  const missing = referenceFontRequiredData()
    .filter(([, pattern]) => !bundled.some((f) => pattern.test(f)))
    .map(([label]) => label)
  if (missing.length > 0) {
    throw new Error(`Frozen sidecar is missing production engine data: ${missing.join(', ')}`)
  }
  return verifyPackagedReferenceFonts({ sidecarDir, bundled, sources })
}

// ---------------------------------------------------------------------------------------------
// Headless regression
// ---------------------------------------------------------------------------------------------

let passed = 0

function check(condition, message) {
  if (!condition) throw new Error(`FAIL: ${message}`)
  passed += 1
}

async function expectReject(promiseOrFn, pattern, message) {
  let error
  try {
    await (typeof promiseOrFn === 'function' ? promiseOrFn() : promiseOrFn)
  } catch (e) {
    error = e
  }
  check(error !== undefined, `${message} (expected an error, none thrown)`)
  check(pattern.test(error.message), `${message} (error did not match ${pattern}: ${error.message})`)
}

function syntheticAsset(name) {
  const body = Buffer.from(`synthetic ${name} payload\n`, 'utf8')
  return name.endsWith('.ttf') ? Buffer.concat([Buffer.from([0x00, 0x01, 0x00, 0x00]), body]) : body
}

async function writeSidecar(root, layoutPrefix, names, overrides = {}) {
  const dir = path.join(root, ...layoutPrefix, ...REFERENCE_FONT_DEST.split('/'))
  await mkdir(dir, { recursive: true })
  for (const name of names) await writeFile(path.join(dir, name), overrides[name] ?? syntheticAsset(name))
  await mkdir(path.join(root, ...layoutPrefix, 'reportlab', 'fonts'), { recursive: true })
  await writeFile(path.join(root, ...layoutPrefix, 'reportlab', 'fonts', 'Vera.ttf'), syntheticAsset('Vera.ttf'))
  await writeFile(path.join(root, 'workpaper-engine'), 'stub executable\n')
}

async function listing(root, separator) {
  return (await walkFiles(root)).map((f) => path.relative(root, f).split(path.sep).join(separator))
}

function missingLabels(bundled) {
  return referenceFontRequiredData()
    .filter(([, pattern]) => !bundled.some((f) => pattern.test(f)))
    .map(([label]) => label)
}

async function selfTest() {
  const tmp = await mkdtemp(path.join(os.tmpdir(), 'wpt-reference-fonts-'))
  try {
    const sourceDir = path.join(tmp, 'standard_fonts')
    await mkdir(sourceDir)
    for (const name of REFERENCE_FONT_ASSETS) await writeFile(path.join(sourceDir, name), syntheticAsset(name))
    const sources = referenceFontSources(sourceDir)

    // Contract: Regular, Bold, Italic, BoldItalic and the license, nothing else.
    check(REFERENCE_FONT_FILES.length === 4, 'four LiberationSans faces are packaged')
    for (const face of ['Regular', 'Bold', 'Italic', 'BoldItalic']) {
      check(REFERENCE_FONT_ASSETS.includes(`LiberationSans-${face}.ttf`), `LiberationSans-${face}.ttf is required`)
    }
    check(REFERENCE_FONT_ASSETS.includes(REFERENCE_FONT_LICENSE), 'Liberation license is required')

    // PyInstaller arguments for both platform delimiters.
    for (const delimiter of [':', ';']) {
      const args = referenceFontAddDataArgs(sources, delimiter)
      check(args.length === REFERENCE_FONT_ASSETS.length * 2, `one --add-data pair per asset (${delimiter})`)
      for (const source of sources) {
        const i = args.indexOf(`${source}${delimiter}${REFERENCE_FONT_DEST}`)
        check(i > 0 && args[i - 1] === '--add-data', `--add-data ${path.basename(source)} (${delimiter})`)
      }
    }
    check(
      (() => {
        try {
          referenceFontAddDataArgs(sources.slice(0, 1))
          return false
        } catch {
          return true
        }
      })(),
      'Regular-only source list is rejected before PyInstaller runs'
    )

    // Source preflight.
    await requireReferenceSources(sources)
    passed += 1
    for (const [index, name] of REFERENCE_FONT_ASSETS.entries()) {
      const partialDir = path.join(tmp, `missing-${index}`)
      await mkdir(partialDir)
      for (const other of REFERENCE_FONT_ASSETS.filter((n) => n !== name)) {
        await writeFile(path.join(partialDir, other), syntheticAsset(other))
      }
      await expectReject(
        requireReferenceSources(referenceFontSources(partialDir)),
        new RegExp(`missing at .*${escapeRegExp(name)}.*npm ci`),
        `missing ${name} source fails the build`
      )
    }
    const badDir = path.join(tmp, 'not-truetype')
    await mkdir(badDir)
    for (const name of REFERENCE_FONT_ASSETS) {
      await writeFile(path.join(badDir, name), name === 'LiberationSans-Bold.ttf' ? 'version https://git-lfs' : syntheticAsset(name))
    }
    await expectReject(
      requireReferenceSources(referenceFontSources(badDir)),
      /LiberationSans-Bold\.ttf is not a TrueType font/,
      'non-TrueType Bold source fails the build'
    )

    // The reported regression: a frozen sidecar that bundles only Regular and the license.
    const regularOnly = path.join(tmp, 'regular-only')
    await writeSidecar(regularOnly, ['_internal'], ['LiberationSans-Regular.ttf', REFERENCE_FONT_LICENSE])
    for (const separator of ['/', '\\']) {
      const bundled = await listing(regularOnly, separator)
      const missing = missingLabels(bundled)
      check(
        missing.length === 3 && ['Bold', 'Italic', 'BoldItalic'].every((f) => missing.includes(`Edit a copy LiberationSans-${f} reference`)),
        `Regular-only sidecar is reported missing Bold, Italic, BoldItalic (${separator}): ${missing.join(', ')}`
      )
      await expectReject(
        verifyPackagedReferenceFonts({ sidecarDir: regularOnly, bundled, sources }),
        /exactly one workpaper_engine\/reference_fonts\/LiberationSans-Bold\.ttf, found 0[\s\S]*LiberationSans-Italic\.ttf, found 0[\s\S]*LiberationSans-BoldItalic\.ttf, found 0/,
        `Regular-only sidecar fails hash verification (${separator})`
      )
    }

    // Complete sidecars on PyInstaller 6 (_internal) and legacy flat layouts, POSIX and Windows listings.
    for (const [label, prefix] of [
      ['_internal', ['_internal']],
      ['flat', []]
    ]) {
      const root = path.join(tmp, `complete-${label}`)
      await writeSidecar(root, prefix, REFERENCE_FONT_ASSETS)
      for (const separator of ['/', '\\']) {
        const bundled = await listing(root, separator)
        check(missingLabels(bundled).length === 0, `complete ${label} sidecar has every asset (${separator})`)
        const verified = await verifyPackagedReferenceFonts({ sidecarDir: root, bundled, sources })
        check(verified.length === REFERENCE_FONT_ASSETS.length, `complete ${label} sidecar verifies every asset (${separator})`)
        for (const entry of verified) {
          const expectedHash = sha256(syntheticAsset(entry.name))
          check(entry.sha256 === expectedHash, `${entry.name} hash recorded for ${label} (${separator})`)
        }
      }
      check(
        (await verifySidecarDirectory(root, sourceDir)).length === REFERENCE_FONT_ASSETS.length,
        `directory verifier accepts complete ${label} sidecar`
      )
    }

    // Each packaged file is hash checked, not only Regular.
    for (const name of REFERENCE_FONT_ASSETS) {
      const root = path.join(tmp, `tampered-${name}`)
      const tampered = Buffer.from(syntheticAsset(name))
      tampered[tampered.length - 2] ^= 0xff
      await writeSidecar(root, ['_internal'], REFERENCE_FONT_ASSETS, { [name]: tampered })
      await expectReject(
        verifyPackagedReferenceFonts({ sidecarDir: root, bundled: await listing(root, path.sep), sources }),
        new RegExp(`${escapeRegExp(name)} differs from .*sha256`),
        `tampered packaged ${name} fails hash verification`
      )
    }

    // Duplicate and unexpected files.
    const duplicate = path.join(tmp, 'duplicate')
    await writeSidecar(duplicate, ['_internal'], REFERENCE_FONT_ASSETS)
    await writeSidecar(duplicate, [], ['LiberationSans-Italic.ttf'])
    await expectReject(
      verifyPackagedReferenceFonts({ sidecarDir: duplicate, bundled: await listing(duplicate, path.sep), sources }),
      /exactly one workpaper_engine\/reference_fonts\/LiberationSans-Italic\.ttf, found 2/,
      'duplicate Italic copy fails verification'
    )
    const extra = path.join(tmp, 'extra')
    await writeSidecar(extra, ['_internal'], [...REFERENCE_FONT_ASSETS, 'Stray.ttf'])
    await expectReject(
      verifyPackagedReferenceFonts({ sidecarDir: extra, bundled: await listing(extra, path.sep), sources }),
      /unexpected files: Stray\.ttf/,
      'unexpected reference font fails verification'
    )

    // build-engine.mjs must take its list, preflight and post-build check from this module.
    const buildEngine = await readFile(path.join(path.dirname(scriptPath), 'build-engine.mjs'), 'utf8')
    check(buildEngine.includes("from './verify-engine-reference-fonts.mjs'"), 'build-engine imports the reference font contract')
    for (const fn of ['requireReferenceSources(', 'referenceFontAddDataArgs(', 'referenceFontRequiredData(', 'verifyPackagedReferenceFonts(']) {
      check(buildEngine.includes(fn), `build-engine calls ${fn.slice(0, -1)}`)
    }
    check(!/LiberationSans-[A-Za-z]+\.ttf/.test(buildEngine), 'build-engine does not hard-code a single LiberationSans face')

    // When pdfjs-dist is installed, the real sources must satisfy the preflight as well.
    const realSources = referenceFontSources(defaultStandardFontsDir())
    const installed = await access(path.dirname(realSources[0]), constants.R_OK).then(
      () => true,
      () => false
    )
    if (installed) {
      await requireReferenceSources(realSources)
      passed += 1
    } else {
      console.log('pdfjs-dist standard_fonts not installed; skipped the installed-source preflight.')
    }
  } finally {
    await rm(tmp, { recursive: true, force: true })
  }
  console.log(`Reference font packaging regression passed (${passed} checks).`)
}

const invokedDirectly = (() => {
  try {
    return Boolean(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(scriptPath)
  } catch {
    return false
  }
})()

if (invokedDirectly) {
  const args = process.argv.slice(2)
  const option = (flag) => {
    const i = args.indexOf(flag)
    return i >= 0 ? args[i + 1] : undefined
  }
  const sidecar = option('--sidecar')
  if (sidecar) {
    const standardFonts = option('--standard-fonts') ?? defaultStandardFontsDir()
    const verified = await verifySidecarDirectory(path.resolve(sidecar), path.resolve(standardFonts))
    for (const entry of verified) console.log(`${entry.sha256}  ${entry.bytes}  ${entry.path}`)
    console.log(`Verified ${verified.length} reference font assets in ${sidecar}.`)
  } else {
    await selfTest()
  }
}
