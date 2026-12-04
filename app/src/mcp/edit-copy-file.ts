/** Private staging and exclusive publication for file-scoped MCP edits. */
import { createHash } from 'node:crypto'
import { closeSync, constants, fstatSync, lstatSync, linkSync, mkdtempSync, openSync,
  readFileSync, readSync, realpathSync, rmSync, statSync } from 'node:fs'
import { connect } from 'node:net'
import path from 'node:path'
import { liveEndpointFile } from '../shared/live-endpoint'

type Identity = { dev: number; ino: number }
const identity = (file: string): Identity => {
  const info = statSync(file)
  return { dev: info.dev, ino: info.ino }
}
const sameIdentity = (left: Identity, right: Identity): boolean =>
  left.dev === right.dev && left.ino === right.ino

export function sha256FileSync(file: string, maxBytes = 128 * 1024 * 1024): string {
  const hash = createHash('sha256')
  const handle = openSync(file, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
  const buffer = Buffer.allocUnsafe(1024 * 1024)
  try {
    const stat = fstatSync(handle)
    if (!stat.isFile() || stat.size > maxBytes) throw new Error('Selected file exceeds the supported size or is not a regular file.')
    let consumed = 0
    while (true) {
      const size = readSync(handle, buffer, 0, Math.min(buffer.length, maxBytes + 1 - consumed), null)
      if (!size) break
      consumed += size
      if (consumed > maxBytes) throw new Error('Selected file grew beyond the supported size.')
      hash.update(buffer.subarray(0, size))
    }
    const current = fstatSync(handle)
    if (consumed !== stat.size || current.size !== stat.size || current.mtimeMs !== stat.mtimeMs)
      throw new Error('The selected file changed while its revision was checked.')
  } finally {
    closeSync(handle)
  }
  return hash.digest('hex')
}

export interface EditCopyStage {
  directory: string
  file: string
  parent: string
  parentIdentity: Identity
  directoryIdentity: Identity
}

export function isEditCopyStagePath(file: string): boolean {
  return file.split(path.sep).some(part => /^\.ledgerpdf-edit-copy-/i.test(part))
}

export function createEditCopyStage(output: string): EditCopyStage {
  const parent = realpathSync(path.dirname(output))
  if (isEditCopyStagePath(output) || isEditCopyStagePath(parent))
    throw new Error('Choose a destination outside the private PDF preparation folder.')
  const parentIdentity = identity(parent)
  // mkdtemp creates a 0700 directory on POSIX. Windows inherits its parent's ACL.
  const directory = mkdtempSync(path.join(parent, '.ledgerpdf-edit-copy-'))
  return { directory, file: path.join(directory, 'draft.pdf'), parent,
    parentIdentity, directoryIdentity: identity(directory) }
}

/** `recheck` and linkSync execute in one JavaScript turn, with no await gap. */
export function publishEditCopyStage(stage: EditCopyStage, output: string,
  expectedOutputSha256: string, recheck: () => void, maxOutputBytes?: number): void {
  if (realpathSync(path.dirname(output)) !== stage.parent ||
      !sameIdentity(identity(stage.parent), stage.parentIdentity) ||
      !sameIdentity(identity(stage.directory), stage.directoryIdentity)) {
    throw new Error('The destination folder changed while preparing this copy. Try again.')
  }
  if (sha256FileSync(stage.file, maxOutputBytes) !== expectedOutputSha256.toLowerCase()) {
    throw new Error('The prepared PDF changed before publication. Try again.')
  }
  recheck()
  if (!sameIdentity(identity(stage.parent), stage.parentIdentity) ||
      !sameIdentity(identity(stage.directory), stage.directoryIdentity)) {
    throw new Error('The private destination folder changed before publication. Try again.')
  }
  try {
    // Same filesystem as the private stage. An atomic hard link creates only
    // an absent final name; the destination is never visible half-written.
    linkSync(stage.file, output)
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (['EPERM', 'ENOTSUP', 'EOPNOTSUPP', 'EXDEV', 'EMLINK'].includes(code ?? '')) {
      throw new Error('This destination drive cannot publish a PDF copy atomically. Choose another approved folder.')
    }
    if (code === 'EEXIST') throw new Error('Refusing to overwrite an existing destination. Choose a new PDF path.')
    throw error
  }
}

export function cleanupEditCopyStage(stage: EditCopyStage,
  remove: (directory: string) => void = (directory) => rmSync(directory, { recursive: true, force: true })): boolean {
  try {
    const actual = lstatSync(stage.directory)
    if (actual.isDirectory() && sameIdentity(actual, stage.directoryIdentity)) {
      remove(stage.directory)
      return true
    }
    // Never recursively remove a directory whose identity changed.
    return false
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'ENOENT'
  }
}

export function liveEndpointSnapshot(): string | null {
  try {
    return readFileSync(liveEndpointFile(), 'utf8')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

/** Authenticate with the same live socket used at MCP startup. A stale socket
 * is harmless; a reachable but unresponsive socket is treated as live. */
export async function assertNoActiveLiveEndpoint(): Promise<string | null> {
  const snapshot = liveEndpointSnapshot()
  if (snapshot === null) return null
  let endpoint: { socketPath: string; token: string }
  try { endpoint = JSON.parse(snapshot) as typeof endpoint }
  catch { throw new Error('Live-access endpoint is unreadable; edit-copy publication is refused.') }
  if (typeof endpoint.socketPath !== 'string' || typeof endpoint.token !== 'string') {
    throw new Error('Live-access endpoint is invalid; edit-copy publication is refused.')
  }
  const active = await new Promise<boolean>((resolve, reject) => {
    const socket = connect(endpoint.socketPath)
    let done = false
    const finish = (value: boolean | Error): void => {
      if (done) return
      done = true
      clearTimeout(timer)
      socket.destroy()
      if (value instanceof Error) reject(value)
      else resolve(value)
    }
    const timer = setTimeout(() => finish(new Error('Live access may be starting; edit-copy publication is refused.')), 2000)
    socket.once('connect', () => socket.write(`${JSON.stringify({ id: 1, verb: 'hello', token: endpoint.token })}\n`))
    socket.once('data', () => finish(true))
    socket.once('close', () => finish(true))
    socket.once('error', (error: NodeJS.ErrnoException) => {
      if (error.code === 'ENOENT' || error.code === 'ECONNREFUSED') finish(false)
      else finish(error)
    })
  })
  if (active) throw new Error('Live access is active or starting; edit-copy apply and restore are refused.')
  return snapshot
}

export function assertLiveEndpointUnchanged(snapshot: string | null): void {
  if (liveEndpointSnapshot() !== snapshot) {
    throw new Error('Live access changed while preparing this copy. Try again with live access off.')
  }
}
