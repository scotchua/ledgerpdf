import { useCallback, useEffect, useRef, useState } from 'react'
import {
  COMMENTS_MAX_LIMIT, validBinderComment,
  type BinderComment, type BinderCommentsResult, type CommentKind, type CommentPlanPage
} from '../../shared/source-comments'
import { sourceOf, type Session } from './session'
export type { BinderComment, CommentKind } from '../../shared/source-comments'

/** Rows requested per IPC call; the panel shows more through the returned cursor. */
const PAGE_ROWS = 50
const MAX_EMPTY_HOPS = 20
const MAX_CONFIRM_HOPS = 12

export type CommentsPlan = {
  /** Changes whenever the binder, its page order, a rotation or a source revision changes. */
  key: string
  pages: CommentPlanPage[]
  /** Binder pages whose source has no verified PDF revision to read. */
  unavailable: number
}

/** The binder as the comment listing reads it: one entry per page instance, in binder order. */
export function makeCommentsPlan(session: Session, binderPath: string | null, documentKey: string): CommentsPlan {
  const pages: CommentPlanPage[] = []
  let unavailable = 0
  session.pages.forEach((page, position) => {
    const source = sourceOf(session, page)
    if (!source || source.kind !== 'pdf' || !source.fingerprint?.sha256 || !source.path) {
      unavailable += 1
      return
    }
    pages.push({ pageId: page.id, binderPage: position + 1, path: source.path,
      sha256: source.fingerprint.sha256, index: page.index, rotate: ((page.rotate % 360) + 360) % 360,
      ...(page.crop ? { crop: page.crop } : {}) })
  })
  return {
    key: JSON.stringify([binderPath, documentKey,
      pages.map((page) => [page.pageId, page.binderPage, page.path, page.sha256, page.index, page.rotate, ...(page.crop ? [page.crop] : [])])]),
    pages, unavailable
  }
}

export type BinderCommentsState = {
  key: string
  comments: BinderComment[]
  nextCursor: string | undefined
  loading: boolean
  error: string
  unlisted: number
  unreadablePages: number
  scannedPages: number
}

const empty = (key: string, loading = false): BinderCommentsState => ({ key, comments: [], nextCursor: undefined,
  loading, error: '', unlisted: 0, unreadablePages: 0, scannedPages: 0 })

/** Only fixed text crosses IPC; drop Electron's "Error invoking remote method" wrapper. */
export function commentsErrorText(error: unknown): string {
  const raw = error instanceof Error ? error.message : ''
  const message = raw.slice(raw.lastIndexOf('Error: ') >= 0 ? raw.lastIndexOf('Error: ') + 7 : 0)
  return message.startsWith('refused: ') ? message.slice(9) : 'Comments could not be read.'
}

export type ConfirmedComment = { status: 'found'; comment: BinderComment } | { status: 'missing' } | { status: 'stale' }

export function useBinderComments(plan: CommentsPlan, open: boolean, kind: CommentKind | ''): {
  state: BinderCommentsState
  more: () => void
  reload: () => void
  confirm: (comment: BinderComment) => Promise<ConfirmedComment>
} {
  const key = `${plan.key}\u0000${kind}\u0000${open}`
  const [refresh, setRefresh] = useState(0)
  const [state, setState] = useState<BinderCommentsState>(() => empty(key))
  const generation = useRef(0)
  const planRef = useRef(plan)
  planRef.current = plan
  const busy = useRef(false)
  const cursor = useRef<string | undefined>(undefined)
  const kindRef = useRef(kind)
  kindRef.current = kind

  const fetchRows = useCallback(async (epoch: number): Promise<void> => {
    if (busy.current) return
    busy.current = true
    const pageIds = new Set(planRef.current.pages.map((page) => page.pageId))
    try {
      for (let hop = 0; hop < MAX_EMPTY_HOPS; hop++) {
        const reply: BinderCommentsResult = await window.wpt.listBinderComments({
          pages: planRef.current.pages, limit: PAGE_ROWS,
          ...(kindRef.current ? { kind: kindRef.current } : {}),
          ...(cursor.current ? { cursor: cursor.current } : {}) })
        if (generation.current !== epoch) return
        const incoming = (Array.isArray(reply.comments) ? reply.comments : [])
          .filter((comment) => validBinderComment(comment, pageIds))
        cursor.current = typeof reply.nextCursor === 'string' ? reply.nextCursor : undefined
        setState((previous) => {
          const seen = new Set(previous.comments.map((comment) => comment.id))
          return { ...previous, key,
            comments: [...previous.comments, ...incoming.filter((comment) => !seen.has(comment.id))],
            nextCursor: cursor.current, error: '', loading: false,
            unlisted: previous.unlisted + (Number.isSafeInteger(reply.unlisted) ? reply.unlisted : 0),
            unreadablePages: previous.unreadablePages + (Number.isSafeInteger(reply.unreadablePages) ? reply.unreadablePages : 0),
            scannedPages: previous.scannedPages + (Number.isSafeInteger(reply.scannedPages) ? reply.scannedPages : 0) }
        })
        // A bounded scan can end before any row; keep going until one appears or the binder ends.
        if (incoming.length > 0 || !cursor.current) return
      }
    } catch (error) {
      if (generation.current !== epoch) return
      setState((previous) => ({ ...previous, loading: false, error: commentsErrorText(error) }))
    } finally {
      if (generation.current === epoch) busy.current = false
    }
  }, [key])

  useEffect(() => {
    const epoch = ++generation.current
    busy.current = false
    cursor.current = undefined
    setState(empty(key, open && plan.pages.length > 0))
    if (open && plan.pages.length > 0) void fetchRows(epoch)
    return () => { ++generation.current }
  }, [key, refresh, fetchRows])

  const more = useCallback(() => {
    if (!cursor.current || busy.current) return
    setState((previous) => ({ ...previous, loading: true }))
    void fetchRows(generation.current)
  }, [fetchRows])

  const reload = useCallback(() => setRefresh((value) => value + 1), [])

  /**
   * Re-read the one page a person chose, from the same source revision, before
   * the viewer is moved: a row can only be shown if the source still says so.
   */
  const confirm = useCallback(async (comment: BinderComment): Promise<ConfirmedComment> => {
    const epoch = generation.current
    const pageIds = new Set(planRef.current.pages.map((page) => page.pageId))
    let next: string | undefined
    for (let hop = 0; hop < MAX_CONFIRM_HOPS; hop++) {
      const reply = await window.wpt.listBinderComments({ pages: planRef.current.pages,
        pageId: comment.pageId, limit: COMMENTS_MAX_LIMIT, ...(next ? { cursor: next } : {}) })
      if (generation.current !== epoch) return { status: 'stale' }
      const fresh = (Array.isArray(reply.comments) ? reply.comments : [])
        .find((candidate) => candidate?.id === comment.id && validBinderComment(candidate, pageIds))
      if (fresh) return { status: 'found', comment: fresh }
      if (typeof reply.nextCursor !== 'string') return { status: 'missing' }
      next = reply.nextCursor
    }
    return { status: 'missing' }
  }, [])

  return { state: state.key === key ? state : empty(key, open && plan.pages.length > 0), more, reload, confirm }
}
