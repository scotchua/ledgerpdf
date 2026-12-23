/**
 * Shared single-source-of-truth location, owner-token locking, expiry, strict corrupt-queue
 * handling, dead-PID reconciliation, and canonical digest helper for agent-to-desktop
 * production handoffs (S7, R2, R4, R5, R7).
 * Node-only: imported by Electron main process and stdio MCP server.
 */

import { spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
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
import type { ProductionHandoffItem } from './production'

export const PROPOSAL_TTL_MS = 7 * 24 * 60 * 60 * 1000 // 7 days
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

export function isPidAlive(pid: number | undefined): boolean {
  if (!pid || !Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === 'EPERM'
  }
}

export function getPidStartTime(pid: number | undefined): string | undefined {
  if (!pid || !Number.isInteger(pid) || pid <= 0 || process.platform === 'win32') return undefined
  try {
    const res = spawnSync('ps', ['-o', 'lstart=', '-p', String(pid)], {
      encoding: 'utf-8',
      timeout: 2000,
      env: { ...process.env, LC_ALL: 'C', TZ: 'UTC' }
    })
    if (res.status === 0 && typeof res.stdout === 'string') {
      const val = res.stdout.trim()
      return val || undefined
    }
  } catch { /* ignore */ }
  return undefined
}

export function isSameProcessAlive(pid: number | undefined, expectedStartTime?: string): boolean {
  if (!isPidAlive(pid)) return false
  if (expectedStartTime) {
    const actual = getPidStartTime(pid)
    if (actual && actual !== expectedStartTime) return false
  }
  return true
}

export function productionHandoffFile(): string {
  return process.env.WPT_PRODUCTION_HANDOFF_FILE || path.join(liveDir(), 'production-handoffs.json')
}

export function isHandoffExpired(item: Pick<ProductionHandoffItem, 'proposedAt'>, nowMs = Date.now()): boolean {
  const ts = Date.parse(item.proposedAt)
  if (!Number.isFinite(ts)) return true
  return nowMs - ts > PROPOSAL_TTL_MS
}

function stableDeepValue(val: unknown): unknown {
  if (val === null || typeof val !== 'object') return val
  if (Array.isArray(val)) return val.map(stableDeepValue)
  const rec = val as Record<string, unknown>
  const out: Record<string, unknown> = {}
  for (const k of Object.keys(rec).sort()) {
    if (rec[k] !== undefined) out[k] = stableDeepValue(rec[k])
  }
  return out
}

export function canonicalProposalDigest(snapshot: {
  id: string
  operation: string
  params: Record<string, unknown>
  inputHashes: Record<string, string>
  destination: string
  willChange: string[]
  potentialLosses: string[]
  warnings?: string[]
  stepErrors?: string[]
  requiredConfirmations?: string[]
  proposedAt: string
  reason: string
}): string {
  const normalized = stableDeepValue({
    id: snapshot.id,
    operation: snapshot.operation,
    params: snapshot.params,
    inputHashes: Object.fromEntries(
      Object.entries(snapshot.inputHashes).map(([k, v]) => [k, v.toLowerCase()])
    ),
    destination: snapshot.destination,
    willChange: snapshot.willChange,
    potentialLosses: snapshot.potentialLosses,
    warnings: snapshot.warnings ?? [],
    stepErrors: snapshot.stepErrors ?? [],
    requiredConfirmations: snapshot.requiredConfirmations ?? [],
    proposedAt: snapshot.proposedAt,
    reason: snapshot.reason
  })
  return createHash('sha256').update(JSON.stringify(normalized)).digest('hex')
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
    if (raw.startsWith('{')) {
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
    }
    const [pidStr] = raw.split(':')
    const pid = Number(pidStr)
    return Number.isInteger(pid) && pid > 0 ? { token: raw, pid, startedAt: 0 } : null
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

export function withHandoffLock<T>(fn: (renew: () => void) => T): T {
  const file = productionHandoffFile()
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
      const code = (err as NodeJS.ErrnoException).code
      if (code !== 'EEXIST') throw err
      // R4/T9: Recover stale lock ONLY if owner process (PID + start time) is gone OR lock age exceeds LOCK_STALE_MS,
      // and verify the token still matches before unlinking so we never remove another holder's lock!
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
        throw new Error('HANDOFF_LOCK_TIMEOUT: Could not acquire handoff queue lock.')
      }
      syncSleep(20)
    }
  }

  const renew = (): void => renewIfTokenMatches(lockPath, myToken)
  try {
    return fn(renew)
  } finally {
    try { closeSync(fd) } catch { /* ignore */ }
    // R4: Verify we still own the lock token before deleting it!
    unlinkIfTokenMatches(lockPath, myToken)
  }
}

export type StrictHandoffReadResult =
  | { ok: true; items: ProductionHandoffItem[] }
  | { ok: false; error: string }

/**
 * R7: Read the handoff queue strictly. NEVER treat corrupt/unreadable JSON as empty
 * and NEVER overwrite it — preserve the damaged file on disk and report the error.
 */
export function readProductionHandoffsStrict(): StrictHandoffReadResult {
  const file = productionHandoffFile()
  try {
    if (!existsSync(file)) return { ok: true, items: [] }
    const raw = readFileSync(file, 'utf-8')
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) {
      return { ok: false, error: 'HANDOFF_QUEUE_CORRUPT: Queue file does not contain a JSON array. File was kept unchanged.' }
    }
    return { ok: true, items: parsed as ProductionHandoffItem[] }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err)
    return { ok: false, error: `HANDOFF_QUEUE_CORRUPT: Queue file could not be read (${msg}). File was kept unchanged.` }
  }
}

export function readProductionHandoffs(): ProductionHandoffItem[] {
  const res = readProductionHandoffsStrict()
  if (!res.ok) throw new Error(res.error)
  return res.items
}

export function writeProductionHandoffs(items: ProductionHandoffItem[]): void {
  const file = productionHandoffFile()
  const dir = path.dirname(file)
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const tmp = path.join(dir, `.production-handoffs-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.tmp`)
  writeFileSync(tmp, JSON.stringify(items, null, 2) + '\n', { encoding: 'utf-8', mode: 0o600 })
  renameSync(tmp, file)
  try { chmodSync(file, 0o600) } catch { /* Windows / unsupported FS */ }
}

/**
 * Lock, reread the freshest queue from disk (throwing without overwriting if corrupt — R7),
 * run mutator, atomically persist, unlock (verifying owner token — R4).
 */
export function mutateProductionHandoffs<T>(
  mutator: (items: ProductionHandoffItem[]) => { items: ProductionHandoffItem[]; result: T; persist?: boolean }
): T {
  return withHandoffLock((renew) => {
    const strict = readProductionHandoffsStrict()
    if (!strict.ok) throw new Error(strict.error)
    const outcome = mutator(strict.items)
    if (outcome.persist !== false) {
      renew()
      writeProductionHandoffs(outcome.items)
    }
    return outcome.result
  })
}

/**
 * R5/T9/T11: Reconcile any claimed (`status: 'running'`) proposal whose owning process (PID + start time) is gone.
 * Safely skips malformed/null entries so one bad entry never breaks the queue.
 */
export function reconcileInterruptedHandoffs(): StrictHandoffReadResult {
  const initial = readProductionHandoffsStrict()
  if (!initial.ok) return initial
  const hasStaleRunning = initial.items.some(
    (it) => it && typeof it === 'object' && it.status === 'running' && !isSameProcessAlive(it.claimedByPid, it.claimedByPidStartTime)
  )
  if (!hasStaleRunning) return initial
  return mutateProductionHandoffs<StrictHandoffReadResult>((items) => {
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
