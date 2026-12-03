/** Bounded local template files; the MCP caller must check approved roots first. */

import { constants } from 'node:fs'
import { open, rm } from 'node:fs/promises'

export const MAX_BOOKMARK_TEMPLATE_BYTES = 64 * 1024

export async function readBookmarkTemplateFile(filePath: string): Promise<unknown> {
  const handle = await open(filePath, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
  try {
    const stat = await handle.stat()
    if (!stat.isFile() || stat.size > MAX_BOOKMARK_TEMPLATE_BYTES) {
      throw new Error('bookmark template must be a regular file of at most 64 KiB')
    }
    const bytes = Buffer.alloc(MAX_BOOKMARK_TEMPLATE_BYTES + 1)
    let length = 0
    while (length < bytes.length) {
      const { bytesRead } = await handle.read(bytes, length, bytes.length - length, null)
      if (!bytesRead) break
      length += bytesRead
    }
    if (length > MAX_BOOKMARK_TEMPLATE_BYTES) throw new Error('bookmark template is too large')
    let json: string
    try { json = new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, length)) }
    catch { throw new Error('bookmark template must be UTF-8') }
    try { return JSON.parse(json) }
    catch { throw new Error('invalid bookmark template JSON') }
  } finally {
    await handle.close()
  }
}

export async function writeBookmarkTemplateFileExclusive(
  filePath: string,
  template: unknown
): Promise<void> {
  const bytes = Buffer.from(JSON.stringify(template, null, 2) + '\n', 'utf8')
  if (bytes.length > MAX_BOOKMARK_TEMPLATE_BYTES) throw new Error('bookmark template is too large')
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
