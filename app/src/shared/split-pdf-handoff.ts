/**
 * Node-only handoff queue for Split PDF agent-to-desktop approvals.
 * Reuses locking, PID-start-time liveness, and canonical digest helpers from
 * `production-handoff.ts` with a dedicated queue file so Split PDF and Document
 * Production handoffs stay isolated.
 */

import { randomUUID } from 'node:crypto'
import {
  chmodSync,
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  statSync,
  unlinkSync,
  utimesSync,
  writeFileSync
} from 'node:fs'
import path from 'node:path'
import { liveDir } from './live-endpoint'
import {
  PROPOSAL_TTL_MS,
  canonicalProposalDigest,
  getPidStartTime,
  isSameProcessAlive
} from './production-handoff'
import type { SplitPdfHandoffItem, SplitPdfHandoffParams, SplitPreviewResult } from './split-pdf'

const LOCK_STALE_MS = 30_000
const LOCK_WAIT_MS = 8_000
const sleepBuf = new Int32Array(new SharedArrayBuffer(4))

function syncSleep(ms: number): void {
  try {
    Atomics.wait(sleepBuf, 0, 0, ms)
  } catch {
    const end = Date.now() + ms
    while (Date.now() < end) { /* fallback */ }
  }
}

export function splitPdfHandoffFile(): string {
  return process.env.WPT_SPLIT_PDF_HANDOFF_FILE || path.join(liveDir(), 'split-pdf-handoffs.json')
}

export function isSplitHandoffExpired(
  item: Pick<SplitPdfHandoffItem, 'proposedAt'>,
  nowMs = Date.now()
): boolean {
  const ts = Date.parse(item.proposedAt)
  if (!Number.isFinite(ts)) return true
  return nowMs - ts > PROPOSAL_TTL_MS
}

export function splitProposalDigest(
  item: Pick<SplitPdfHandoffItem, 'id' | 'params' | 'proposedAt' | 'reason'>,
  freshPreview: SplitPreviewResult
): string {
  return canonicalProposalDigest({
    id: item.id,
    operation: 'split_pdf_apply',
    params: {
      path: item.params.path,
      output_dir: item.params.output_dir,
      mode: item.params.mode,
      pages_per_part: item.params.pages_per_part ?? null,
      prefix: item.params.prefix ?? ''
    },
    inputHashes: { [item.params.path]: freshPreview.source_sha256 },
    destination: item.params.output_dir,
    willChange: freshPreview.parts.map((p) => `${p.filename}:${p.page_range_display}`),
    potentialLosses: freshPreview.will_strip_binder_session
      ? ['Embedded editable LedgerPDF binder session will be stripped']
      : freshPreview.omitted_links > 0 || freshPreview.omitted_bookmarks > 0
        ? [`${freshPreview.omitted_links} cross-part link(s), ${freshPreview.omitted_bookmarks} cross-part bookmark(s) removed`]
        : [],
    warnings: freshPreview.warnings,
    requiredConfirmations: freshPreview.will_strip_binder_session ? ['confirm_strip_session'] : [],
    proposedAt: item.proposedAt,
    reason: item.reason
  })
}

interface LockPayload {
  token: string
  pid: number
  startedAt: number
  pidStartTime?: string
}

function readLockPayload(lockPath: string): LockPayload | null {
  try {
    const raw = readFileSync(lockPath, 'utf-8').trim()
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<LockPayload>
    if (typeof parsed.token === 'string' && typeof parsed.pid === 'number') {
      return {
        token: parsed.token,
        pid: parsed.pid,
        startedAt: Number(parsed.startedAt ?? 0),
        ...(typeof parsed.pidStartTime === 'string' ? { pidStartTime: parsed.pidStartTime } : {})
      }
    }
    return null
  } catch {
    return null
  }
}

function renewLock(lockPath: string, expectedToken: string): void {
  const cur = readLockPayload(lockPath)
  if (cur && cur.token === expectedToken) {
    try {
      const now = new Date()
      utimesSync(lockPath, now, now)
    } catch { /* ignore */ }
  }
}

function unlinkLock(lockPath: string, expectedToken: string): void {
  const cur = readLockPayload(lockPath)
  if (cur && cur.token === expectedToken) {
    try { unlinkSync(lockPath) } catch { /* ignore */ }
  }
}

function withSplitLock<T>(fn: (renew: () => void) => T): T {
  const file = splitPdfHandoffFile()
  mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
  const lockPath = `${file}.lock`
  const deadline = Date.now() + LOCK_WAIT_MS
  const myToken = randomUUID()
  const myStartTime = getPidStartTime(process.pid)
  const payload: LockPayload = {
    token: myToken,
    pid: process.pid,
    startedAt: Date.now(),
    ...(myStartTime ? { pidStartTime: myStartTime } : {})
  }
  let fd: number | null = null
  while (fd === null) {
    try {
      fd = openSync(lockPath, 'wx', 0o600)
      writeFileSync(fd, JSON.stringify(payload) + '\n', 'utf-8')
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== 'EEXIST') throw err
      try {
        const st = statSync(lockPath)
        const existing = readLockPayload(lockPath)
        const dead = existing !== null && !isSameProcessAlive(existing.pid, existing.pidStartTime)
        const old = Date.now() - st.mtimeMs > LOCK_STALE_MS
        if (existing && (dead || old)) {
          unlinkLock(lockPath, existing.token)
          continue
        }
        if (!existing && old) {
          unlinkSync(lockPath)
          continue
        }
      } catch {
        continue
      }
      if (Date.now() >= deadline) {
        throw new Error('HANDOFF_LOCK_TIMEOUT: Could not acquire split handoff queue lock.')
      }
      syncSleep(20)
    }
  }
  try {
    return fn(() => renewLock(lockPath, myToken))
  } finally {
    try { closeSync(fd) } catch { /* ignore */ }
    unlinkLock(lockPath, myToken)
  }
}

export type StrictSplitHandoffRead =
  | { ok: true; items: SplitPdfHandoffItem[] }
  | { ok: false; error: string }

export function readSplitHandoffsStrict(): StrictSplitHandoffRead {
  const file = splitPdfHandoffFile()
  try {
    if (!existsSync(file)) return { ok: true, items: [] }
    const parsed = JSON.parse(readFileSync(file, 'utf-8'))
    if (!Array.isArray(parsed)) {
      return { ok: false, error: 'HANDOFF_QUEUE_CORRUPT: Queue file does not contain a JSON array.' }
    }
    return { ok: true, items: parsed as SplitPdfHandoffItem[] }
  } catch (err) {
    return {
      ok: false,
      error: `HANDOFF_QUEUE_CORRUPT: ${err instanceof Error ? err.message : String(err)}`
    }
  }
}

function writeSplitHandoffs(items: SplitPdfHandoffItem[]): void {
  const file = splitPdfHandoffFile()
  const dir = path.dirname(file)
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const tmp = path.join(dir, `.split-pdf-handoffs-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.tmp`)
  writeFileSync(tmp, JSON.stringify(items, null, 2) + '\n', { encoding: 'utf-8', mode: 0o600 })
  renameSync(tmp, file)
  try { chmodSync(file, 0o600) } catch { /* Windows */ }
}

export function mutateSplitHandoffs<T>(
  mutator: (items: SplitPdfHandoffItem[]) => { items: SplitPdfHandoffItem[]; result: T; persist?: boolean }
): T {
  return withSplitLock((renew) => {
    const strict = readSplitHandoffsStrict()
    if (!strict.ok) throw new Error(strict.error)
    const outcome = mutator(strict.items)
    if (outcome.persist !== false) {
      renew()
      writeSplitHandoffs(outcome.items)
    }
    return outcome.result
  })
}

export function reconcileInterruptedSplitHandoffs(): StrictSplitHandoffRead {
  const initial = readSplitHandoffsStrict()
  if (!initial.ok) return initial
  const stale = initial.items.some(
    (it) => it && typeof it === 'object' && it.status === 'running' && !isSameProcessAlive(it.claimedByPid, it.claimedByPidStartTime)
  )
  if (!stale) return initial
  return mutateSplitHandoffs<StrictSplitHandoffRead>((items) => {
    let changed = false
    for (const it of items) {
      if (it && typeof it === 'object' && it.status === 'running' && !isSameProcessAlive(it.claimedByPid, it.claimedByPidStartTime)) {
        it.status = 'interrupted'
        it.resolvedAt = new Date().toISOString()
        it.resolutionNote = 'interrupted, check output folder'
        changed = true
      }
    }
    return { items, result: { ok: true, items }, persist: changed }
  })
}

export function createSplitHandoffItem(params: SplitPdfHandoffParams, reason: string): SplitPdfHandoffItem {
  return {
    id: `sph_${randomUUID()}`,
    status: 'pending',
    params,
    reason,
    proposedAt: new Date().toISOString()
  }
}

export { getPidStartTime }
