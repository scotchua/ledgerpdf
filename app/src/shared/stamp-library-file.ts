/** Bounded local file I/O. Callers authorize the path before using this module. */

import { constants } from 'node:fs'
import { open, rm } from 'node:fs/promises'
import {
  STAMP_LIBRARY_MAX_BYTES,
  parseStampLibrary,
  type StampLibrary
} from './stamp-library'

export async function readStampLibraryFile(filePath: string): Promise<StampLibrary> {
  const handle = await open(filePath, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
  try {
    const stats = await handle.stat()
    if (!stats.isFile() || stats.size > STAMP_LIBRARY_MAX_BYTES) {
      throw new Error('stamp library must be a regular file of at most 64 KiB')
    }
    const bytes = Buffer.alloc(STAMP_LIBRARY_MAX_BYTES + 1)
    let length = 0
    while (length < bytes.length) {
      const { bytesRead } = await handle.read(bytes, length, bytes.length - length, null)
      if (!bytesRead) break
      length += bytesRead
    }
    if (length > STAMP_LIBRARY_MAX_BYTES) throw new Error('stamp library is too large')
    let json: string
    try { json = new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, length)) }
    catch { throw new Error('stamp library is not UTF-8') }
    return parseStampLibrary(json)
  } finally {
    await handle.close()
  }
}

export async function writeStampLibraryFileExclusive(
  filePath: string,
  library: StampLibrary
): Promise<void> {
  const validated = parseStampLibrary(library)
  const bytes = Buffer.from(JSON.stringify(validated, null, 2) + '\n', 'utf8')
  if (bytes.length > STAMP_LIBRARY_MAX_BYTES) throw new Error('stamp library is too large')
  const handle = await open(filePath, 'wx', 0o600)
  let complete = false
  try {
    await handle.writeFile(bytes)
    await handle.sync()
    complete = true
  } finally {
    await handle.close()
    if (!complete) await rm(filePath, { force: true })
  }
}
