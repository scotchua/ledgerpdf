import type { BinderComment } from '../../shared/source-comments'
import { nativeNotePage, type NativeNotePage } from './native-note-page'
import type { Session } from './session'

/**
 * The listed parent a reply would answer, and the page it lives on. The page is
 * resolved through the comment's own binder page id to its exact source PDF,
 * fingerprint, physical page and binder rotation. Only a saved record is read; the
 * main process re-verifies every claim, and the engine resolves the parent object
 * from the opaque comment id.
 */
export type CommentReplyTarget = { page: NativeNotePage; comment: BinderComment }

export function commentReplyTarget(session: Session, comment: BinderComment): CommentReplyTarget | null {
  const page = nativeNotePage(session, comment.pageId)
  return page ? { page, comment } : null
}
