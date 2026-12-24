/**
 * Shared Node-only queue for agent-to-desktop native PDF editor handoffs.
 * Mirrors `production-handoff.ts`: owner-token locking, 7-day expiry, strict
 * corrupt-queue preservation, dead-PID reconciliation, and canonical approvalDigest.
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
  canonicalProposalDigest,
  getPidStartTime,
  isSameProcessAlive,
  PROPOSAL_TTL_MS
} from './production-handoff'

import type {
  NativeEditorHandoffItem,
  NativeEditorHandoffStatus,
  NativeEditorHandoffView
} from './native-editor'
export type { NativeEditorHandoffItem, NativeEditorHandoffStatus, NativeEditorHandoffView }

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

export function nativeEditorHandoffFile(): string {
  return process.env.WPT_NATIVE_EDITOR_HANDOFF_FILE || path.join(liveDir(), 'native-editor-handoffs.json')
}

export function isNativeEditorHandoffExpired(item: Pick<NativeEditorHandoffItem, 'proposedAt'>, nowMs = Date.now()): boolean {
  const ts = Date.parse(item.proposedAt)
  if (!Number.isFinite(ts)) return true
  return nowMs - ts > PROPOSAL_TTL_MS
}

export function nativeEditorApprovalDigest(snapshot: {
  id: string
  pageIndex: number
  operations: Array<Record<string, unknown>>
  inputHashes: Record<string, string>
  destination: string
  willChange: string[]
  potentialLosses: string[]
  warnings: string[]
  requiredConfirmations: string[]
  proposedAt: string
  reason: string
}): string {
  return canonicalProposalDigest({
    id: snapshot.id,
    operation: 'native_edit_apply',
    params: { pageIndex: snapshot.pageIndex, operations: snapshot.operations },
    inputHashes: snapshot.inputHashes,
    destination: snapshot.destination,
    willChange: snapshot.willChange,
    potentialLosses: snapshot.potentialLosses,
    warnings: snapshot.warnings,
    stepErrors: [],
    requiredConfirmations: snapshot.requiredConfirmations,
    proposedAt: snapshot.proposedAt,
    reason: snapshot.reason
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

function renewIfTokenMatches(lockPath: string, expectedToken: string): void {
  const cur = readLockPayload(lockPath)
  if (cur && cur.token === expectedToken) {
    try {
      const now = new Date()
      utimesSync(lockPath, now, now)
    } catch { /* already gone */ }
  }
}

function unlinkIfTokenMatches(lockPath: string, expectedToken: string): void {
  const cur = readLockPayload(lockPath)
  if (cur && cur.token === expectedToken) {
    try { unlinkSync(lockPath) } catch { /* already gone */ }
  }
}

export function withNativeEditorHandoffLock<T>(fn: (renew: () => void) => T): T {
  const file = nativeEditorHandoffFile()
  const dir = path.dirname(file)
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const lockPath = `${file}.lock`
  const deadline = Date.now() + LOCK_WAIT_MS
  const myToken = randomUUID()
  const myStartTime = getPidStartTime(process.pid)
  const myPayload: LockPayload = {
    token: myToken,
    pid: process.pid,
    startedAt: Date.now(),
    ...(myStartTime ? { pidStartTime: myStartTime } : {})
  }
  let fd: number | null = null

  while (fd === null) {
    try {
      fd = openSync(lockPath, 'wx', 0o600)
      writeFileSync(fd, JSON.stringify(myPayload) + '\n', 'utf-8')
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== 'EEXIST') throw err
      try {
        const st = statSync(lockPath)
        const existing = readLockPayload(lockPath)
        const ownerDead = existing !== null && !isSameProcessAlive(existing.pid, existing.pidStartTime)
        const tooOld = Date.now() - st.mtimeMs > LOCK_STALE_MS
        if (existing && (ownerDead || tooOld)) {
          unlinkIfTokenMatches(lockPath, existing.token)
          continue
        }
        if (!existing && tooOld) {
          unlinkSync(lockPath)
          continue
        }
      } catch {
        continue
      }
      if (Date.now() >= deadline) {
        throw new Error('HANDOFF_LOCK_TIMEOUT: Could not acquire native editor handoff queue lock.')
      }
      syncSleep(20)
    }
  }

  try {
    return fn(() => renewIfTokenMatches(lockPath, myToken))
  } finally {
    try { closeSync(fd) } catch { /* ignore */ }
    unlinkIfTokenMatches(lockPath, myToken)
  }
}

export type StrictNativeEditorHandoffRead =
  | { ok: true; items: NativeEditorHandoffItem[] }
  | { ok: false; error: string }

export function readNativeEditorHandoffsStrict(): StrictNativeEditorHandoffRead {
  const file = nativeEditorHandoffFile()
  try {
    if (!existsSync(file)) return { ok: true, items: [] }
    const parsed = JSON.parse(readFileSync(file, 'utf-8'))
    if (!Array.isArray(parsed)) {
      return { ok: false, error: 'HANDOFF_QUEUE_CORRUPT: Queue file does not contain a JSON array. File was kept unchanged.' }
    }
    return { ok: true, items: parsed as NativeEditorHandoffItem[] }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err)
    return { ok: false, error: `HANDOFF_QUEUE_CORRUPT: Queue file could not be read (${msg}). File was kept unchanged.` }
  }
}

function writeNativeEditorHandoffs(items: NativeEditorHandoffItem[]): void {
  const file = nativeEditorHandoffFile()
  const dir = path.dirname(file)
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const tmp = path.join(dir, `.native-editor-handoffs-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.tmp`)
  writeFileSync(tmp, JSON.stringify(items, null, 2) + '\n', { encoding: 'utf-8', mode: 0o600 })
  renameSync(tmp, file)
  try { chmodSync(file, 0o600) } catch { /* Windows / unsupported FS */ }
}

export function mutateNativeEditorHandoffs<T>(
  mutator: (items: NativeEditorHandoffItem[]) => { items: NativeEditorHandoffItem[]; result: T; persist?: boolean }
): T {
  return withNativeEditorHandoffLock((renew) => {
    const strict = readNativeEditorHandoffsStrict()
    if (!strict.ok) throw new Error(strict.error)
    const outcome = mutator(strict.items)
    if (outcome.persist !== false) {
      renew()
      writeNativeEditorHandoffs(outcome.items)
    }
    return outcome.result
  })
}

export function reconcileInterruptedNativeEditorHandoffs(): StrictNativeEditorHandoffRead {
  const initial = readNativeEditorHandoffsStrict()
  if (!initial.ok) return initial
  const hasStale = initial.items.some(
    (it) => it && typeof it === 'object' && it.status === 'running' && !isSameProcessAlive(it.claimedByPid, it.claimedByPidStartTime)
  )
  if (!hasStale) return initial
  return mutateNativeEditorHandoffs<StrictNativeEditorHandoffRead>((items) => {
    let changed = false
    for (const it of items) {
      if (it && typeof it === 'object' && it.status === 'running' && !isSameProcessAlive(it.claimedByPid, it.claimedByPidStartTime)) {
        it.status = 'interrupted'
        it.resolvedAt = new Date().toISOString()
        it.resolutionNote = 'interrupted, check output'
        changed = true
      }
    }
    return { items, result: { ok: true, items }, persist: changed }
  })
}
