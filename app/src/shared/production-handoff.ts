/**
 * Shared single-source-of-truth location for agent-to-desktop production handoffs (C3).
 * Both Electron main process and the stdio MCP server import this exact helper,
 * matching `agent-roots.ts` and `live-endpoint.ts`.
 */

import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { liveDir } from './live-endpoint'
import type { ProductionHandoffItem } from './production'

export function productionHandoffFile(): string {
  return process.env.WPT_PRODUCTION_HANDOFF_FILE || path.join(liveDir(), 'production-handoffs.json')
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
  const tmp = path.join(dir, `.production-handoffs-${process.pid}-${Date.now()}.tmp`)
  writeFileSync(tmp, JSON.stringify(items, null, 2) + '\n', { encoding: 'utf-8', mode: 0o600 })
  renameSync(tmp, file)
  try { chmodSync(file, 0o600) } catch { /* Windows / unsupported FS */ }
}
