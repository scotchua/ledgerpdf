/**
 * The waiting line for agent changes a person asked to approve one at a time.
 *
 * It lives in the main process, which owns the socket. The window can show the
 * oldest action and say yes or no; an agent can only ask, wait or take its own
 * request back. An action leaves this line exactly once, and leaving is what
 * makes it impossible to apply later: a decision must name an action that is
 * still here, first in line and unexpired.
 */
import { randomUUID } from 'node:crypto'
import type { LiveApprovalItem, LiveApprovalView, LiveChangeDescription } from '../shared/live-approval'

export const APPROVAL_TIMEOUT_MS = 5 * 60_000
export const MAX_WAITING_PER_CONNECTION = 20
export const MAX_WAITING = 60

export const REJECTED =
  'The person at the keyboard rejected this change. The binder was not changed. Ask them before trying it again.'
export const CHANGED =
  'The binder changed after the agent read it. Its stale change was refused; retry against the current binder.'

export interface ApprovalRequest extends LiveChangeDescription {
  connection: number
  agent: string
  revision: number
  documentId: string
  timeoutMs?: number
}

/** Handed to the caller on approval. `finish` reports whether the change really landed. */
export interface Approval {
  finish: (error?: string) => void
}

export interface DecisionResult {
  ok: boolean
  error?: string
}

interface Waiting {
  item: LiveApprovalItem
  request: ApprovalRequest
  timer: NodeJS.Timeout
  resolve: (approval: Approval) => void
  reject: (error: Error) => void
}

export class ApprovalQueue {
  private line: Waiting[] = []
  /** An approved change is still landing. The next one waits, so order holds. */
  private applying = false

  constructor(
    private readonly changed: (view: LiveApprovalView) => void,
    private readonly now: () => number = Date.now
  ) {}

  view(notice?: string): LiveApprovalView {
    return {
      current: this.applying ? null : this.line[0]?.item ?? null,
      waiting: this.line.length,
      ...(notice ? { notice } : {})
    }
  }

  request(request: ApprovalRequest): Promise<Approval> {
    const own = this.line.filter((w) => w.request.connection === request.connection).length
    if (this.line.length >= MAX_WAITING || own >= MAX_WAITING_PER_CONNECTION) {
      return Promise.reject(new Error(
        'Too many changes are already waiting for approval. This one was refused; retry after they are decided.'))
    }
    const timeoutMs = request.timeoutMs ?? APPROVAL_TIMEOUT_MS
    const requestedAt = this.now()
    const id = randomUUID()
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => this.expire(id), timeoutMs)
      this.line.push({
        item: {
          id, agent: request.agent, lines: request.lines, pages: request.pages,
          requestedAt, expiresAt: requestedAt + timeoutMs
        },
        request, timer, resolve, reject
      })
      this.changed(this.view())
    })
  }

  async decide(id: unknown, decision: unknown): Promise<DecisionResult> {
    if (decision !== 'approve' && decision !== 'reject') return { ok: false, error: 'Choose approve or reject.' }
    if (this.applying) return { ok: false, error: 'The last approved change is still being applied.' }
    const first = this.line[0]
    if (!first || first.item.id !== id) return { ok: false, error: 'That change is no longer waiting.' }
    // A sleeping computer can fire the timer late. The clock decides, not the timer.
    if (this.now() >= first.item.expiresAt) {
      this.expire(first.item.id)
      return { ok: false, error: 'That change waited too long and expired. Nothing was applied.' }
    }
    this.take(first)
    if (decision === 'reject') {
      first.reject(new Error(REJECTED))
      this.changed(this.view())
      return { ok: true }
    }
    this.applying = true
    this.changed(this.view())
    const error = await new Promise<string | undefined>((finish) => first.resolve({ finish }))
    this.applying = false
    this.changed(this.view())
    return error ? { ok: false, error } : { ok: true }
  }

  /** The binder moved on. Anything prepared against an earlier state no longer means what it said. */
  binderChanged(revision: number, documentId: string): void {
    this.drop((w) => w.request.documentId !== documentId || w.request.revision < revision, CHANGED,
      (agent) => `The binder changed, so the waiting change from ${agent} was refused. The agent can ask again.`)
  }

  /** The agent stopped waiting or its connection ended. */
  withdraw(connection: number): void {
    this.drop((w) => w.request.connection === connection,
      'The agent stopped waiting, so this change was withdrawn. The binder was not changed.',
      (agent) => `${agent} stopped waiting, so its change was withdrawn. Nothing was applied.`)
  }

  /** Live access ended, the binder closed or the app is quitting. */
  close(reason: string): void {
    this.drop(() => true, `${reason} The change was still waiting for approval and was not applied.`,
      () => 'Waiting agent changes were dropped. Nothing was applied.')
  }

  private expire(id: string): void {
    this.drop((w) => w.item.id === id,
      'Nobody approved this change in time, so it expired. The binder was not changed and this request can no longer apply.',
      (agent) => `A change from ${agent} waited too long and expired. Nothing was applied.`)
  }

  private take(entry: Waiting): void {
    clearTimeout(entry.timer)
    this.line = this.line.filter((w) => w !== entry)
  }

  private drop(match: (w: Waiting) => boolean, message: string, notice: (agent: string) => string): void {
    const gone = this.line.filter(match)
    if (!gone.length) return
    for (const entry of gone) {
      this.take(entry)
      entry.reject(new Error(message))
    }
    this.changed(this.view(notice(gone[0].item.agent)))
  }
}
