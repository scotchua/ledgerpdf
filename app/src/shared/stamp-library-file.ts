/** Bounded local file I/O. Callers authorize the path before using this module. */

import { constants } from 'node:fs'
import { open, rm } from 'node:fs/promises'
import {
  STAMP_LIBRARY_MAX_BYTES,
  STAMP_LIBRARY_GRAPHIC_MAX_BYTES,
  parseStampLibrary,
  verifyStampLibraryAssets,
  type VerifyGraphicAsset,
  type StampLibrary
} from './stamp-library'

async function verifiedLibrary(raw: unknown, verifyAsset?: VerifyGraphicAsset): Promise<StampLibrary> {
  const library = parseStampLibrary(raw)
  if (library.version === 1) return library
  if (!verifyAsset) throw new Error('graphic stamp library requires engine artwork verification')
  return verifyStampLibraryAssets(library, verifyAsset)
}

export async function readStampLibraryFile(
  filePath: string,
  verifyAsset?: VerifyGraphicAsset
): Promise<StampLibrary> {
  const handle = await open(filePath, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
  try {
    const stats = await handle.stat()
    if (!stats.isFile() || stats.size > STAMP_LIBRARY_GRAPHIC_MAX_BYTES) {
      throw new Error('stamp library must be a regular file of at most 8 MiB')
    }
    const bytes = Buffer.alloc(STAMP_LIBRARY_GRAPHIC_MAX_BYTES + 1)
    let length = 0
    while (length < bytes.length) {
      const { bytesRead } = await handle.read(bytes, length, bytes.length - length, null)
      if (!bytesRead) break
      length += bytesRead
    }
    if (length > STAMP_LIBRARY_GRAPHIC_MAX_BYTES) throw new Error('stamp library is too large')
    let json: string
    try { json = new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, length)) }
    catch { throw new Error('stamp library is not UTF-8') }
    if (length > STAMP_LIBRARY_MAX_BYTES) {
      let version: unknown
      try { version = (JSON.parse(json) as { version?: unknown })?.version } catch { /* old oversized v1 rejection */ }
      if (version !== 2) throw new Error('stamp library must be a regular file of at most 64 KiB')
    }
    return await verifiedLibrary(json, verifyAsset)
  } finally {
    await handle.close()
  }
}

export async function writeStampLibraryFileExclusive(
  filePath: string,
  library: StampLibrary,
  verifyAsset?: VerifyGraphicAsset
): Promise<void> {
  const validated = await verifiedLibrary(library, verifyAsset)
  const bytes = Buffer.from(JSON.stringify(validated, null, 2) + '\n', 'utf8')
  const maxBytes = validated.version === 1 ? STAMP_LIBRARY_MAX_BYTES : STAMP_LIBRARY_GRAPHIC_MAX_BYTES
  if (bytes.length > maxBytes) throw new Error('stamp library is too large')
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
