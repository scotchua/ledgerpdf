import { access, mkdir, readdir } from 'node:fs/promises'
import { constants } from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const noOpenCv = process.argv.includes('--no-opencv') || process.env.WPT_NO_OPENCV === '1'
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
console.log(
  `Packaging Python ${pythonInfo.version}: ${pythonInfo.executable} (base ${pythonInfo.base_prefix})${noOpenCv ? ' [--no-opencv permissive build]' : ''}`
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
  ...(noOpenCv ? ['--exclude-module', 'cv2', '--exclude-module', 'opencv_python_headless'] : []),
  '--paths',
  engineDir,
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
if (noOpenCv) {
  const forbidden = /(?:^|[\\/])(?:cv2|opencv|libavcodec|libavformat|libavutil|libswscale|libswresample)/i
  const bundled = await walkFiles(sidecarDir)
  const hits = bundled.filter((f) => forbidden.test(path.relative(sidecarDir, f)))
  if (hits.length > 0) {
    throw new Error(`--no-opencv build leaked OpenCV/FFmpeg binaries: ${hits.slice(0, 5).join(', ')}`)
  }
  console.log(`Verified --no-opencv sidecar contains zero OpenCV/FFmpeg binaries (${bundled.length} files scanned).`)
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
console.log(`Frozen engine ready: ${executable} (${result.version})`)
