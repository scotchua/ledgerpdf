import assert from 'node:assert/strict'
import { isChangedSourceStatus, writeFailureStatus } from '../src/renderer/src/write-status'

const instruction = 'Restore the original source file, then try again.'
const cases: Array<[boolean, string, string]> = [
  [false, 'ValueError: source changed since import: <synthetic-source>', 'Save'],
  [false, 'ValueError: source changed during export: <synthetic-source>', 'Save'],
  [true, 'ValueError: source changed since import: <synthetic-source>', 'Copy'],
  [true, 'ValueError: source changed during export: <synthetic-source>', 'Copy']
]
for (const [flatten, error, label] of cases) {
  const text = writeFailureStatus(flatten, error)
  assert.equal(text, `${label} failed — a source file changed. ${instruction}`)
  assert.ok(!text.includes('<synthetic-source>'))
}

// Only the real prefix at the start of the error counts.
for (const error of ['source changed since import: <x>', 'Error: ValueError: source changed since import: <x>',
  'ValueError: other problem: source changed during export:']) {
  assert.ok(!isChangedSourceStatus(writeFailureStatus(false, error)))
  assert.ok(!/ValueError/.test(writeFailureStatus(false, error)), error)
}

// A mark too large for its page is explained without the Python class name.
assert.equal(writeFailureStatus(true, 'ValueError: The calculator tape on page 3 is larger than the page. Split it.'),
  'Copy failed. The calculator tape on page 3 is larger than the page. Split it.')
assert.equal(writeFailureStatus(true, 'ValueError: The text note on page 12 has more words than the page can hold.'),
  'Copy failed. The text note on page 12 has more words than the page can hold.')

// A plain sentence is kept. A class name, an error number or a path never reaches the person.
assert.equal(writeFailureStatus(false, 'disk is full'), 'Save failed. Disk is full')
assert.equal(writeFailureStatus(true, 'disk is full'), 'Copy failed. Disk is full')
// Only the known refusal gets the full-width recovery row.
assert.ok(isChangedSourceStatus(writeFailureStatus(false, 'ValueError: source changed since import: <x>')))
assert.ok(isChangedSourceStatus(writeFailureStatus(true, 'ValueError: source changed during export: <x>')))
assert.ok(!isChangedSourceStatus(writeFailureStatus(false, 'disk is full')))
assert.ok(!isChangedSourceStatus('Saved.'))

// A reviewed source that is genuinely gone points to Locate original, with no raw path.
import { isMissingSourceStatus } from '../src/renderer/src/write-status'
const OLD = '/synthetic/old-folder/Source A.pdf'
const OTHER = '/synthetic/old-folder/Source B.pdf'
const DEST = '/synthetic/out/Binder.pdf'
const context = { destination: DEST, sources: [{ path: OLD, canLocate: true }, { path: OTHER, canLocate: false }] }
const notFound = (file: string): string => `FileNotFoundError: [Errno 2] No such file or directory: '${file}'`
const locateText = 'A reviewed source file is missing. Choose Locate original to point it at the moved or renamed file, or restore it, then try again.'
for (const flatten of [false, true]) {
  const label = flatten ? 'Copy' : 'Save'
  const missing = writeFailureStatus(flatten, notFound(OLD), context)
  assert.equal(missing, `${label} failed. ${locateText}`)
  assert.ok(!missing.includes('synthetic') && !missing.includes('Errno') && !/[0-9a-f]{16}/.test(missing) && !missing.includes('—'))
  assert.ok(isMissingSourceStatus(missing) && !isChangedSourceStatus(missing))
}
// No saved identity: Locate original would refuse, so it is not offered.
assert.equal(writeFailureStatus(false, notFound(OTHER), context),
  'Save failed. A source file is missing. Restore the original source file, then try again.')
assert.ok(isMissingSourceStatus(writeFailureStatus(false, notFound(OTHER), context)))
// Windows repr: doubled backslashes, WinError 2, double quotes around a path with an apostrophe.
const winPath = 'C:\\Reviewed\\Source A.pdf'
const winContext = { destination: 'C:\\Out\\Binder.pdf', sources: [{ path: winPath, canLocate: true }] }
assert.equal(writeFailureStatus(false, "FileNotFoundError: [WinError 2] The system cannot find the file specified: 'C:\\\\Reviewed\\\\Source A.pdf'", winContext),
  `Save failed. ${locateText}`)
const apostrophe = "/synthetic/Client's folder/Source.pdf"
assert.equal(writeFailureStatus(false, `FileNotFoundError: [Errno 2] No such file or directory: "${apostrophe}"`,
  { sources: [{ path: apostrophe, canLocate: true }] }), `Save failed. ${locateText}`)

// Destination and unrelated problems keep their own meaning. A missing file is
// not assumed to be an input.
const destinationFolder = notFound('/synthetic/out/gone-folder/Binder.pdf.tmp')
const GONE = 'A file or folder it needs is no longer there. Check that the folder still exists, then try again.'
assert.equal(writeFailureStatus(false, destinationFolder, context), `Save failed. ${GONE}`)
assert.equal(writeFailureStatus(true, destinationFolder, context), `Copy failed. ${GONE}`)
assert.equal(writeFailureStatus(false, notFound(DEST), { ...context, sources: [{ path: DEST, canLocate: true }] }),
  `Save failed. ${GONE}`)
const replaceFailure = `FileNotFoundError: [Errno 2] No such file or directory: '${OLD}' -> '${DEST}'`
assert.equal(writeFailureStatus(false, replaceFailure, context), `Save failed. ${GONE}`)
assert.equal(writeFailureStatus(false, notFound('/synthetic/elsewhere/Unknown.pdf'), context),
  `Save failed. ${GONE}`)
assert.equal(writeFailureStatus(false, notFound(OLD)), `Save failed. ${GONE}`)
const LOCKED = 'The file may be open in another program, or you may not have permission to save there. Close it, or choose another name or folder.'
const FULL = 'The disk is full. Free some space, then try again.'
for (const [error, said] of [
  ["PermissionError: [Errno 13] Permission denied: '/synthetic/out/Binder.pdf'", LOCKED],
  // What Windows says when Acrobat has the file open.
  ["PermissionError: [WinError 32] The process cannot access the file because it is being used by another process: 'C:\\\\Out\\\\Binder.pdf'", LOCKED],
  ["PermissionError: [WinError 5] Access is denied: 'C:\\\\Out\\\\a.tmp' -> 'C:\\\\Out\\\\Binder.pdf'", LOCKED],
  ['OSError: [Errno 28] No space left on device', FULL],
  ['OSError: [WinError 112] There is not enough space on the disk', FULL],
  ["NotADirectoryError: [Errno 20] Not a directory: '/synthetic/old-folder/Source A.pdf'", GONE],
  [`Error: ${notFound(OLD)}`, GONE],
  ['AccessibleExportRefusal: PDFUA_UNEMBEDDED_FONT: Cannot tag this copy: a font is not embedded.', 'Cannot tag this copy: a font is not embedded.'],
  ["KeyError: '/Root'", 'LedgerPDF could not write the file. Try again, or choose another folder.']
]) {
  assert.equal(writeFailureStatus(false, error, context), `Save failed. ${said}`)
  assert.ok(!isMissingSourceStatus(writeFailureStatus(false, error, context)))
}
// A changed source keeps its own instruction, even with a context.
assert.equal(writeFailureStatus(false, 'ValueError: source changed since import: /synthetic/old-folder/Source A.pdf (expected a, got b)', context),
  `Save failed — a source file changed. ${instruction}`)
assert.ok(!isMissingSourceStatus('Saved.') && !isMissingSourceStatus(`Save failed — a source file changed. ${instruction}`))
console.log('write status ok')
