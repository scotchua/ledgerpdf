import type { IpcMain, IpcMainInvokeEvent } from 'electron'
import {
  RecipientPreviewError,
  parseRecipientPagePreview,
  parseRecipientPagePreviewRequest,
  recipientPagePreviewCommand,
  type RecipientPagePreviewReply,
  type RecipientPagePreviewRequest,
  type RecipientPreviewFailure
} from '../shared/recipient-page-preview-desktop'

/**
 * Picture of one page of the recipient copy, before anything is written.
 *
 * Read-only by construction: no save dialog, no output grant, no journal entry,
 * no change to the binder. The request cannot name a destination (the schema is
 * closed), and every source the writer could open must already be one the
 * reader may open.
 */

export interface RecipientPreviewDependencies {
  /** Must throw for any path the person has not authorized this session, exactly as the reader does. */
  authorizeSource: (candidate: unknown) => string
  runEngine: (command: unknown) => Promise<{ ok: boolean; result?: unknown }>
  /** Runs after the engine returns. Throw to drop the result (the sender stopped being trusted). */
  afterEngine?: () => void
}

function failure(code: RecipientPreviewFailure): RecipientPagePreviewReply {
  return { ok: false, code }
}

/** Validate, authorize, render, then verify. Resolves to data or a stable failure code, never raw text. */
export async function previewRecipientPage(
  raw: unknown,
  deps: RecipientPreviewDependencies
): Promise<RecipientPagePreviewReply> {
  const request = ((): RecipientPagePreviewRequest | null => {
    try { return parseRecipientPagePreviewRequest(raw) } catch { return null }
  })()
  if (!request) return failure('invalid-request')
  const authorize = (): Record<string, string> => Object.fromEntries(
    Object.entries(request.binder.sources).map(([key, value]) => [key, deps.authorizeSource(value)]))
  let sources: Record<string, string>
  try { sources = authorize() } catch { return failure('unauthorized') }

  let reply: { ok: boolean; result?: unknown }
  try { reply = await deps.runEngine(recipientPagePreviewCommand(request, sources)) } catch { return failure('unavailable') }
  deps.afterEngine?.()
  // A grant withdrawn while the engine ran must not release its output.
  try {
    const again = authorize()
    if (Object.keys(sources).some(key => again[key] !== sources[key])) return failure('unauthorized')
  } catch { return failure('unauthorized') }
  if (!reply.ok) return failure('unavailable')

  try {
    const hasIndex = request.binder.bookmark_index_preview_id !== undefined
    const preview = parseRecipientPagePreview(reply.result, {
      page: request.page,
      binderPages: request.binder.pages.length,
      hasIndex,
      ...(request.max_edge !== undefined ? { maxEdge: request.max_edge } : {})
    })
    return { ok: true, preview }
  } catch (error) {
    return failure(error instanceof RecipientPreviewError ? error.code : 'invalid-result')
  }
}

export function registerRecipientPagePreviewIpc({ ipcMain, assertTrusted, authorizeSource, runEngine }:
  RecipientPreviewDependencies & {
    ipcMain: Pick<IpcMain, 'handle'>
    assertTrusted: (event: IpcMainInvokeEvent) => void
  }): void {
  // One page render is a full rebuild of the copy. A window gets one at a time.
  const running = new Set<number>()
  ipcMain.handle('engine:recipientPagePreview', async (event, raw: unknown) => {
    assertTrusted(event)
    if (running.has(event.sender.id)) return failure('busy')
    running.add(event.sender.id)
    try {
      return await previewRecipientPage(raw, { authorizeSource, runEngine, afterEngine: () => assertTrusted(event) })
    } finally {
      running.delete(event.sender.id)
    }
  })
}
