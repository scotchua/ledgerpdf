/** Node-only validation and exclusive publication of the internal register. */
import { createHash } from 'node:crypto'
import { closeSync, constants, fstatSync, fsyncSync, linkSync, lstatSync,
  mkdtempSync, openSync, realpathSync, rmdirSync, statSync, unlinkSync, writeSync } from 'node:fs'
import path from 'node:path'
import { z } from 'zod'
import { sha256FileSync } from '../mcp/edit-copy-file'
import { checkedRegisterPreview, parseRegister, registerDigest,
  type ExceptionRegister } from './exception-register'

const MAX_WORKBOOK_BYTES = 2 * 1024 * 1024
const MAX_BASE64_LENGTH = Math.ceil(MAX_WORKBOOK_BYTES / 3) * 4
const workbookResult = z.object({
  previewId: registerDigest,
  exceptionCount: z.number().int().positive().max(1_000),
  followUpCount: z.number().int().nonnegative().max(5_000),
  workbookBase64: z.string().min(4).max(MAX_BASE64_LENGTH),
  workbookSha256: registerDigest
}).strict()

export interface CheckedWorkbook { bytes: Buffer; sha256: string }

export function checkedWorkbook(raw: unknown, plan: ExceptionRegister,
                                previewId: string): CheckedWorkbook {
  const current = parseRegister(plan)
  const result = workbookResult.safeParse(raw)
  if (!result.success || !registerDigest.safeParse(previewId).success ||
      result.data.previewId !== previewId) {
    throw new Error('The prepared workbook did not match the selected preview.')
  }
  checkedRegisterPreview(result.data, current)
  const encoded = result.data.workbookBase64
  if (encoded.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) {
    throw new Error('The prepared workbook encoding is invalid.')
  }
  const bytes = Buffer.from(encoded, 'base64')
  if (bytes.length < 100 || bytes.length > MAX_WORKBOOK_BYTES ||
      bytes.toString('base64') !== encoded || bytes.subarray(0, 4).toString('hex') !== '504b0304') {
    throw new Error('The prepared workbook bytes are invalid or exceed 2 MiB.')
  }
  const digest = createHash('sha256').update(bytes).digest('hex')
  if (digest !== result.data.workbookSha256) {
    throw new Error('The prepared workbook hash does not match its bytes.')
  }
  return { bytes, sha256: digest }
}

type Identity = { dev: number; ino: number }
const sameIdentity = (a: Identity, b: Identity): boolean => a.dev === b.dev && a.ino === b.ino
const identity = (file: string): Identity => {
  const stat = lstatSync(file)
  return { dev: stat.dev, ino: stat.ino }
}

/** The callback must synchronously recheck the selected binder and file grant. */
export function publishWorkbook(output: string, workbook: CheckedWorkbook,
                                recheck: () => void): { warning?: string } {
  if (!path.isAbsolute(output) || !/\.xlsx$/i.test(output)) {
    throw new Error('Choose an absolute new .xlsx workbook destination.')
  }
  if (!Buffer.isBuffer(workbook.bytes) || workbook.bytes.length < 100 ||
      workbook.bytes.length > MAX_WORKBOOK_BYTES ||
      createHash('sha256').update(workbook.bytes).digest('hex') !== workbook.sha256) {
    throw new Error('The prepared workbook changed before publication.')
  }
  const parent = realpathSync(path.dirname(output))
  if (!statSync(parent).isDirectory()) throw new Error('Choose an existing destination folder.')
  const destination = path.join(parent, path.basename(output))
  try {
    lstatSync(destination)
    throw new Error('Refusing to overwrite an existing workbook.')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  const parentId = identity(parent)
  const bytes = Buffer.from(workbook.bytes)
  const directory = mkdtempSync(path.join(parent, '.ledgerpdf-exception-register-'))
  const directoryId = identity(directory)
  const staged = path.join(directory, 'draft.xlsx')
  let stagedId: Identity | null = null
  let failure: unknown = null
  try {
    const fd = openSync(staged, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL |
      (constants.O_NOFOLLOW ?? 0), 0o600)
    try {
      for (let offset = 0; offset < bytes.length;) {
        const written = writeSync(fd, bytes, offset, bytes.length - offset)
        if (written <= 0) throw new Error('The private workbook stage could not be written.')
        offset += written
      }
      fsyncSync(fd)
      const stat = fstatSync(fd)
      if (!stat.isFile() || stat.size !== bytes.length)
        throw new Error('The private workbook stage changed while writing.')
      stagedId = { dev: stat.dev, ino: stat.ino }
    } finally {
      closeSync(fd)
    }
    if (sha256FileSync(staged, MAX_WORKBOOK_BYTES) !== workbook.sha256 ||
        !sameIdentity(identity(staged), stagedId)) {
      throw new Error('The private workbook stage changed before publication.')
    }
    recheck()
    if (realpathSync(path.dirname(output)) !== parent ||
        !sameIdentity(identity(parent), parentId) ||
        !sameIdentity(identity(directory), directoryId) ||
        !sameIdentity(identity(staged), stagedId)) {
      throw new Error('The workbook destination changed before publication.')
    }
    try {
      linkSync(staged, destination)
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code
      if (code === 'EEXIST') throw new Error('Refusing to overwrite an existing workbook.')
      if (['EPERM', 'ENOTSUP', 'EOPNOTSUPP', 'EXDEV', 'EMLINK'].includes(code ?? '')) {
        throw new Error('This destination drive cannot publish the workbook atomically.')
      }
      throw error
    }
    if (!sameIdentity(identity(destination), stagedId) ||
        sha256FileSync(destination, MAX_WORKBOOK_BYTES) !== workbook.sha256 ||
        !sameIdentity(identity(destination), stagedId)) {
      throw new Error('The workbook was published, but its final bytes could not be verified.')
    }
  } catch (error) {
    failure = error
  }
  let cleaned = false
  try {
    if (sameIdentity(identity(directory), directoryId)) {
      if (stagedId) {
        if (!sameIdentity(identity(staged), stagedId))
          throw new Error('The private workbook stage was replaced.')
        unlinkSync(staged)
      }
      rmdirSync(directory)
      cleaned = true
    }
  } catch { /* A changed or occupied private stage is left intact. */ }
  if (failure) {
    const message = failure instanceof Error ? failure.message : 'Workbook publication failed.'
    throw new Error(message + (cleaned ? '' : ' Private workbook stage cleanup was incomplete.'))
  }
  return cleaned ? {} : { warning: 'The workbook was saved, but private stage cleanup was incomplete.' }
}
