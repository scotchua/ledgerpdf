/**
 * Shared single-source-of-truth location, locking, expiry, and canonical digest helper
 * for agent-to-desktop production handoffs (S7).
 * Node-only: imported by Electron main process and stdio MCP server.
 */

import { createHash } from 'node:crypto'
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
    proposedAt: snapshot.proposedAt,
    reason: snapshot.reason
  })
  return createHash('sha256').update(JSON.stringify(normalized)).digest('hex')
}

export function withHandoffLock<T>(fn: () => T): T {
  const file = productionHandoffFile()
  const dir = path.dirname(file)
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const lockPath = `${file}.lock`
  const deadline = Date.now() + LOCK_WAIT_MS
  let fd: number | null = null

  while (fd === null) {
    try {
      fd = openSync(lockPath, 'wx', 0o600)
      writeFileSync(fd, `${process.pid}:${Date.now()}\n`, 'utf-8')
    } catch (err) {
      const code = (err as NodeJS.ErrnoException).code
      if (code !== 'EEXIST') throw err
      // Recover stale lock left behind by a crashed process
      try {
        const st = statSync(lockPath)
        if (Date.now() - st.mtimeMs > LOCK_STALE_MS) {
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

  try {
    return fn()
  } finally {
    try { closeSync(fd) } catch { /* ignore */ }
    try { unlinkSync(lockPath) } catch { /* ignore */ }
  }
}

export function readProductionHandoffs(): ProductionHandoffItem[] {
  const file = productionHandoffFile()
  try {
    if (!existsSync(file)) return []
    const parsed = JSON.parse(readFileSync(file, 'utf-8'))
    return Array.isArray(parsed) ? (parsed as ProductionHandoffItem[]) : []
  } catch {
    return []
  }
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
 * Lock, reread the freshest queue from disk, run mutator, atomically persist, unlock.
 * Ensures two windows/processes never lose concurrent proposals or double-claim one (S7).
 */
export function mutateProductionHandoffs<T>(
  mutator: (items: ProductionHandoffItem[]) => { items: ProductionHandoffItem[]; result: T; persist?: boolean }
): T {
  return withHandoffLock(() => {
    const current = readProductionHandoffs()
    const outcome = mutator(current)
    if (outcome.persist !== false) {
      writeProductionHandoffs(outcome.items)
    }
    return outcome.result
  })
}
