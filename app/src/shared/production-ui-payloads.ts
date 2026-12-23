/**
 * Single-source-of-truth desktop write payload builders shared by
 * DocumentProductionWorkspace.tsx and verify-production-stage1-round2-desktop-ipc.mjs (S5).
 */

import { PRODUCTION_MULTI_SOURCE_OPS, type ProductionWriteOp } from './production'

export interface DesktopSelectedFile {
  path: string
  name: string
  sha256: string
}

export interface DesktopWriteContext {
  source: DesktopSelectedFile | null
  outputPath: string
  outputDir: string
}

export function buildDesktopWritePayload(
  op: ProductionWriteOp,
  args: Record<string, unknown>,
  ctx: DesktopWriteContext,
  needsDir = false
): Record<string, unknown> {
  const targetOut = needsDir ? ctx.outputDir : ctx.outputPath
  const isMultiSource = PRODUCTION_MULTI_SOURCE_OPS.has(op)
  return {
    ...args,
    ...(!isMultiSource && ctx.source ? { path: ctx.source.path, expected_sha256: ctx.source.sha256 } : {}),
    ...(needsDir ? { output_dir: targetOut } : { output: targetOut })
  }
}

export function buildPosterTileArgs(cols = 2, rows = 2, overlapPt = 18): Record<string, unknown> {
  return { cols, rows, overlap_pt: overlapPt }
}

export function buildAssembleArgs(
  batchFiles: DesktopSelectedFile[],
  includeToc: boolean,
  includeIndex: boolean
): Record<string, unknown> {
  return {
    items: batchFiles.map((f) => ({ kind: 'document', sourcePath: f.path })),
    include_toc: includeToc,
    include_index: includeIndex
  }
}

export function buildPortfolioArgs(batchFiles: DesktopSelectedFile[]): Record<string, unknown> {
  return {
    items: batchFiles.map((f) => ({ sourcePath: f.path, name: f.name }))
  }
}

export function buildWorkflowRunArgs(
  workflowId: string,
  batchFiles: DesktopSelectedFile[],
  source: DesktopSelectedFile | null,
  dryRun: boolean
): Record<string, unknown> {
  return {
    workflow_id: workflowId,
    input_paths: batchFiles.length > 0 ? batchFiles.map((f) => f.path) : (source ? [source.path] : []),
    dry_run: dryRun
  }
}
