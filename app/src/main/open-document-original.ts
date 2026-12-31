import { realpath, realpathSync, statSync, type BigIntStats } from 'node:fs'
import { stat } from 'node:fs/promises'
import path from 'node:path'
import type { EditCopyOriginalRequest } from '../shared/edit-copy'
import { isEditCopyStagePath, sha256FileSync } from '../mcp/edit-copy-file'
import { authorizeBinderFindSource } from './binder-find'
import { isPrivateWorkingPdf } from './persistence'

export const MAX_OPEN_ORIGINAL_BYTES = 128 * 1024 * 1024
export const OPEN_ORIGINAL_UNAVAILABLE =
  'This binder page has no verified original PDF. Choose the PDF yourself.'

export type OpenDocumentOriginalRequest = EditCopyOriginalRequest

export interface VerifiedOpenDocument {
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
  sha256: string
  pageCount: number
  sourceIndex: number
}

export interface OpenDocumentAuthorizeDeps {
  /**
   * Main-process grant check for a binder page's original file. Must accept only
   * a path the person opened in this session (never an agent-pushed source),
   * confirm it still resolves to the granted file, and return that canonical path.
   */
  authorizeOriginal?: (path: string) => string
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
  /**
   * Set only when the open document itself is being changed. Accepts the private
   * file the document is made of right now, which is otherwise never an original.
   */
  isDocumentFile?: (canonical: string) => boolean
  /** Upper bound on verified PDF size in bytes (defaults to 128 MiB). */
  maxBytes?: number
}

/** Plain, user-safe refusal from the shared open-document original boundary. */
export class OpenDocumentOriginalError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'OpenDocumentOriginalError'
  }
}

const nativeRealpath = (file: string): Promise<string> =>
  new Promise((resolve, reject) =>
    realpath.native(file, (error, resolved) => (error ? reject(error) : resolve(resolved)))
  )

/**
 * Person-opened inputs only, with no agent roots or agent-pushed sources.
 * Shared across every PDF tool that starts on the open binder page's PDF.
 */
export function createPersonOpenedAuthorizer(grants: {
  allowedInputs: ReadonlySet<string>
  openedInputCanonical: ReadonlyMap<string, string>
}): (candidate: string) => string {
  return (candidate: string) =>
    authorizeBinderFindSource(candidate, {
      allowedInputs: grants.allowedInputs,
      openedInputCanonical: grants.openedInputCanonical,
      agentSessionCanonical: new Map(),
      currentAgentRoots: []
    })
}

/**
 * Shared boundary for a binder page's original. `authorize` keeps its existing
 * semantics (person-opened Binder Find check, grant spelling from open-time
 * realpath) and decides whether this exact path may be used at all. Once
 * authorized, return the native canonical path of that same file and refuse if
 * the granted spelling names any other file.
 */
export function authorizeNativeOriginal(
  chosen: string,
  authorize: (path: string) => string,
  native: (path: string) => string = realpathSync.native
): string {
  const granted = authorize(chosen)
  const canonical = native(chosen)
  if (native(granted) !== canonical) throw new Error('refused: opened source path has changed')
  return canonical
}

export function isApplicationPrivateOriginal(
  chosen: string,
  canonical: string,
  isActiveWorkingCopy?: (canonical: string) => boolean
): boolean {
  if (isActiveWorkingCopy?.(canonical)) return true
  return [chosen, canonical].some((p) => isEditCopyStagePath(p) || isPrivateWorkingPdf(p))
}

/** A private file is refused, unless it is the open document and that is what was asked for. */
function refusedAsPrivate(chosen: string, canonical: string, deps: OpenDocumentAuthorizeDeps): boolean {
  if (deps.isDocumentFile?.(canonical)) return [chosen, canonical].some(isEditCopyStagePath)
  return isApplicationPrivateOriginal(chosen, canonical, deps.isActiveWorkingCopy)
}

export function parseOpenDocumentOriginalRequest(raw: unknown): OpenDocumentOriginalRequest {
  if (typeof raw !== 'object' || !raw || Array.isArray(raw)) {
    throw new OpenDocumentOriginalError(OPEN_ORIGINAL_UNAVAILABLE)
  }
  const { path: file, sha256, pageCount, sourceIndex } = raw as Partial<OpenDocumentOriginalRequest>
  if (
    typeof file !== 'string' ||
    !file ||
    file.length > 4096 ||
    file.includes('\0') ||
    !path.isAbsolute(file) ||
    typeof sha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(sha256) ||
    typeof pageCount !== 'number' ||
    !Number.isSafeInteger(pageCount) ||
    pageCount < 1 ||
    typeof sourceIndex !== 'number' ||
    !Number.isSafeInteger(sourceIndex) ||
    sourceIndex < 0 ||
    sourceIndex >= pageCount
  ) {
    throw new OpenDocumentOriginalError(OPEN_ORIGINAL_UNAVAILABLE)
  }
  return { path: file, sha256, pageCount, sourceIndex }
}

/**
 * Verify a renderer's claim about the currently open binder page's original PDF.
 *
 * Accepts only a regular `.pdf` file the person explicitly opened in this session
 * (never an agent-pushed file, never a private working copy or staging draft),
 * pins its canonical native path and `(dev, ino)` identity, and proves its live
 * bytes match the recorded SHA-256. Read-only for that one file; never grants a
 * folder or an output path.
 */
export async function verifyOpenDocumentOriginal(
  raw: unknown,
  deps: OpenDocumentAuthorizeDeps
): Promise<VerifiedOpenDocument> {
  const request = parseOpenDocumentOriginalRequest(raw)
  const maxBytes = deps.maxBytes ?? MAX_OPEN_ORIGINAL_BYTES
  if (!deps.authorizeOriginal) throw new OpenDocumentOriginalError(OPEN_ORIGINAL_UNAVAILABLE)
  const chosen = path.resolve(request.path)
  let canonical: string
  try {
    canonical = authorizeNativeOriginal(chosen, deps.authorizeOriginal)
  } catch {
    throw new OpenDocumentOriginalError(
      'This binder page’s original PDF was not opened from your computer in this session. Choose the PDF yourself.'
    )
  }
  if (
    path.extname(chosen).toLowerCase() !== '.pdf' ||
    path.extname(canonical).toLowerCase() !== '.pdf'
  ) {
    throw new OpenDocumentOriginalError(
      'This binder page does not come from a PDF. Choose the PDF yourself.'
    )
  }
  if (refusedAsPrivate(chosen, canonical, deps)) {
    throw new OpenDocumentOriginalError(
      'This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself.'
    )
  }
  let currentCanonical: string
  let before: BigIntStats
  try {
    currentCanonical = await nativeRealpath(chosen)
    before = await stat(currentCanonical, { bigint: true })
  } catch {
    throw new OpenDocumentOriginalError(
      'The original PDF is no longer available. Choose the PDF yourself.'
    )
  }
  if (currentCanonical !== canonical) {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  if (!before.isFile()) {
    throw new OpenDocumentOriginalError(
      'The original PDF is no longer available. Choose the PDF yourself.'
    )
  }
  if (before.size > BigInt(maxBytes)) {
    throw new OpenDocumentOriginalError('Choose a saved PDF up to 128 MiB.')
  }
  try {
    if (sha256FileSync(canonical, maxBytes) !== request.sha256) throw new Error('changed')
  } catch {
    throw new OpenDocumentOriginalError(
      'The original PDF has changed since it was added to the binder. Choose the PDF yourself.'
    )
  }
  try {
    const afterCanonical = await nativeRealpath(chosen)
    const after = await stat(afterCanonical, { bigint: true })
    if (
      afterCanonical !== canonical ||
      !after.isFile() ||
      after.dev !== before.dev ||
      after.ino !== before.ino ||
      after.size !== before.size
    ) {
      throw new Error('moved')
    }
  } catch {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  return {
    chosen,
    canonical,
    dev: before.dev,
    ino: before.ino,
    sha256: request.sha256,
    pageCount: request.pageCount,
    sourceIndex: request.sourceIndex
  }
}

/**
 * Re-verify after an awaited engine read or dialog that the granted file still
 * resolves to the same canonical path, inode, active grant and SHA-256 bytes.
 */
export async function reverifyOpenDocumentOriginal(
  verified: VerifiedOpenDocument,
  deps: OpenDocumentAuthorizeDeps
): Promise<void> {
  const maxBytes = deps.maxBytes ?? MAX_OPEN_ORIGINAL_BYTES
  if (!deps.authorizeOriginal) {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  let regranted = false
  try {
    regranted = authorizeNativeOriginal(verified.chosen, deps.authorizeOriginal) === verified.canonical
  } catch {
    regranted = false
  }
  if (!regranted || refusedAsPrivate(verified.chosen, verified.canonical, deps)) {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  try {
    const currentCanonical = await nativeRealpath(verified.chosen)
    const info = await stat(currentCanonical, { bigint: true })
    if (
      currentCanonical !== verified.canonical ||
      !info.isFile() ||
      info.dev !== verified.dev ||
      info.ino !== verified.ino ||
      info.size > BigInt(maxBytes)
    ) {
      throw new Error('moved')
    }
    if (sha256FileSync(verified.canonical, maxBytes) !== verified.sha256) {
      throw new Error('changed')
    }
  } catch {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
}

/** Synchronous variant for publication callbacks with no await gap. */
export function reverifyOpenDocumentOriginalSync(
  verified: VerifiedOpenDocument,
  deps: OpenDocumentAuthorizeDeps
): void {
  const maxBytes = deps.maxBytes ?? MAX_OPEN_ORIGINAL_BYTES
  if (!deps.authorizeOriginal) {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  let regranted = false
  try {
    regranted = authorizeNativeOriginal(verified.chosen, deps.authorizeOriginal) === verified.canonical
  } catch {
    regranted = false
  }
  if (!regranted || refusedAsPrivate(verified.chosen, verified.canonical, deps)) {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
  try {
    const currentCanonical = realpathSync.native(verified.chosen)
    const info = statSync(currentCanonical, { bigint: true })
    if (
      currentCanonical !== verified.canonical ||
      !info.isFile() ||
      info.dev !== verified.dev ||
      info.ino !== verified.ino ||
      info.size > BigInt(maxBytes) ||
      sha256FileSync(verified.canonical, maxBytes) !== verified.sha256
    ) {
      throw new Error('changed')
    }
  } catch {
    throw new OpenDocumentOriginalError(
      'The original PDF moved or was replaced. Choose the PDF yourself.'
    )
  }
}
