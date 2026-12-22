/**
 * Shared Node-only canonical path resolution, symlink/dangling-link refusal,
 * and single-list hash binding helper used by BOTH MCP and Electron main IPC (S1/S2/S8).
 */

import { createHash } from 'node:crypto'
import { existsSync, lstatSync, readFileSync, realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { isPathInsideRoot } from './agent-roots'
import {
  isAbsolutePath,
  rewriteProductionPaths,
  validateProductionWriteArgs,
  type PathPair,
  type ProductionWriteOp
} from './production'

export function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

export function resolveApprovedReadFile(rawPath: string, roots: string[]): string {
  if (!isAbsolutePath(rawPath)) {
    throw new Error(`RELATIVE_PATH: Input path must be absolute: ${path.basename(rawPath)}`)
  }
  if (!roots.length) {
    throw new Error('NO_APPROVED_ROOTS: No approved agent folders are configured.')
  }
  const normalized = path.normalize(rawPath)
  let lst
  try {
    lst = lstatSync(normalized)
  } catch {
    throw new Error(`MISSING_SOURCE: Input file not found: ${path.basename(normalized)}`)
  }
  if (lst.isSymbolicLink() && !existsSync(normalized)) {
    throw new Error(`DANGLING_SYMLINK: Input symlink target does not exist: ${path.basename(normalized)}`)
  }
  const real = realpathSync(normalized)
  const st = statSync(real)
  if (!st.isFile()) {
    throw new Error(`INVALID_SOURCE: Input path is not a regular file: ${path.basename(real)}`)
  }
  if (!roots.some((r) => isPathInsideRoot(r, real))) {
    throw new Error(`PATH_OUTSIDE_ROOT: Input file is outside approved folders: ${path.basename(real)}`)
  }
  return real
}

export function resolveApprovedOutputPath(
  rawPath: string,
  roots: string[],
  kind: 'file' | 'dir',
  opts: { allowExistingRegularFile?: boolean; allowExistingDirSymlink?: boolean } = {}
): string {
  if (!isAbsolutePath(rawPath)) {
    throw new Error(`RELATIVE_PATH: Output path must be absolute: ${path.basename(rawPath)}`)
  }
  if (!roots.length) {
    throw new Error('NO_APPROVED_ROOTS: No approved agent folders are configured.')
  }
  const normalized = path.normalize(rawPath)
  const parsed = path.parse(normalized)
  const segments = normalized.slice(parsed.root.length).split(path.sep).filter((s) => s && s !== '.')
  if (segments.some((s) => s === '..')) {
    throw new Error('PATH_TRAVERSAL: Output path cannot contain traversal segments.')
  }

  // Walk every existing component from root downward to catch dangling links everywhere
  let cur = parsed.root
  let i = 0
  while (i < segments.length) {
    const nxt = path.join(cur, segments[i])
    let lst
    try {
      lst = lstatSync(nxt)
    } catch {
      break
    }
    const isLast = i === segments.length - 1
    if (lst.isSymbolicLink()) {
      if (!existsSync(nxt)) {
        throw new Error(`DANGLING_SYMLINK: Output path contains a dangling symlink: ${segments[i]}`)
      }
      if (isLast && kind === 'file') {
        throw new Error(`SYMLINK_REFUSED: Output file cannot be a symlink: ${segments[i]}`)
      }
      if (isLast && kind === 'dir' && opts.allowExistingDirSymlink === false) {
        throw new Error(`SYMLINK_REFUSED: Output folder cannot be a symlink: ${segments[i]}`)
      }
      const real = realpathSync(nxt)
      const rst = statSync(real)
      if (isLast && kind === 'dir' && !rst.isDirectory()) {
        throw new Error(`INVALID_OUTPUT: Output folder symlink is not a directory: ${segments[i]}`)
      }
      if (!isLast && !rst.isDirectory()) {
        throw new Error(`INVALID_OUTPUT: Output path component is not a directory: ${segments[i]}`)
      }
      cur = real
      i += 1
      continue
    }
    if (isLast && kind === 'file') {
      if (lst.isDirectory()) {
        throw new Error(`INVALID_OUTPUT: Output file path is a directory: ${segments[i]}`)
      }
      if (!opts.allowExistingRegularFile) {
        throw new Error(`OUTPUT_EXISTS: Destination already exists: ${segments[i]}`)
      }
    } else if (!lst.isDirectory()) {
      throw new Error(`INVALID_OUTPUT: Output path component is not a directory: ${segments[i]}`)
    }
    cur = nxt
    i += 1
  }

  const existingReal = realpathSync(cur)
  const resolved = i < segments.length ? path.join(existingReal, ...segments.slice(i)) : existingReal
  if (!roots.some((r) => isPathInsideRoot(r, resolved))) {
    throw new Error(`PATH_OUTSIDE_ROOT: Output path is outside approved folders: ${path.basename(resolved)}`)
  }
  return resolved
}

export interface CanonicalizedOperation {
  canonicalArgs: Record<string, unknown>
  inputHashes: Record<string, string>
  rawReadPairs: PathPair[]
  rawWriteFilePairs: PathPair[]
  rawWriteDirPairs: PathPair[]
}

export function injectExpectedHashes(
  operation: ProductionWriteOp,
  args: Record<string, unknown>,
  inputHashes: Record<string, string>
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...args }
  const lookup = (raw: string | undefined): string | undefined => {
    if (!raw) return undefined
    return inputHashes[raw]
  }
  if (typeof next.path === 'string') {
    const h = lookup(next.path)
    if (h) next.expected_sha256 = h
  }
  if (typeof next.attachment_path === 'string') {
    const h = lookup(next.attachment_path)
    if (h) next.attachment_expected_sha256 = h
  }
  if (Array.isArray(next.documents)) {
    next.documents = next.documents.map((d) => {
      const rec = d as Record<string, unknown>
      const h = typeof rec.sourcePath === 'string' ? lookup(rec.sourcePath) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (operation === 'production_portfolio_create') {
    for (const key of ['items', 'files'] as const) {
      if (Array.isArray(next[key])) {
        next[key] = (next[key] as unknown[]).map((d) => {
          const rec = d as Record<string, unknown>
          const h = typeof rec.sourcePath === 'string' ? lookup(rec.sourcePath) : undefined
          return h ? { ...rec, expectedSha256: h } : rec
        })
      }
    }
  }
  if (operation === 'production_assemble' && Array.isArray(next.items)) {
    const attach = (nodes: unknown[]): unknown[] =>
      nodes.map((n) => {
        const rec = n as Record<string, unknown>
        const out: Record<string, unknown> = { ...rec }
        if (typeof rec.sourcePath === 'string') {
          const h = lookup(rec.sourcePath)
          if (h) out.expectedSha256 = h
        }
        if (Array.isArray(rec.items)) out.items = attach(rec.items)
        return out
      })
    next.items = attach(next.items)
  }
  if (next.watermark && typeof next.watermark === 'object') {
    const wm = { ...(next.watermark as Record<string, unknown>) }
    if (typeof wm.imagePath === 'string') {
      const h = lookup(wm.imagePath)
      if (h) wm.imageExpectedSha256 = h
    }
    if (typeof wm.pdfPath === 'string') {
      const h = lookup(wm.pdfPath)
      if (h) wm.pdfExpectedSha256 = h
    }
    next.watermark = wm
  }
  if (Array.isArray(next.embedded_files)) {
    next.embedded_files = next.embedded_files.map((ef) => {
      const rec = ef as Record<string, unknown>
      const h = typeof rec.path === 'string' ? lookup(rec.path) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (operation === 'production_workflow_run') {
    next.expected_sha256s = { ...inputHashes }
  }
  return next
}

export function canonicalizeAndHashOperation(
  operation: ProductionWriteOp,
  rawArgs: Record<string, unknown>,
  resolvers: {
    resolveRead: (raw: string) => string
    resolveWriteFile: (raw: string, key: string) => string
    resolveWriteDir: (raw: string, key: string) => string
  }
): CanonicalizedOperation {
  const validated = validateProductionWriteArgs(operation, rawArgs)
  const { rewrittenArgs, readPairs, writeFilePairs, writeDirPairs } = rewriteProductionPaths(validated, {
    mapRead: resolvers.resolveRead,
    mapWriteFile: resolvers.resolveWriteFile,
    mapWriteDir: resolvers.resolveWriteDir
  })

  const inputHashes: Record<string, string> = {}
  const inputInodes = new Set<string>()
  for (const pair of readPairs) {
    if (!(pair.resolved in inputHashes)) {
      inputHashes[pair.resolved] = sha256File(pair.resolved)
      const st = statSync(pair.resolved, { bigint: true })
      inputInodes.add(`${st.dev}:${st.ino}`)
    }
  }
  if (Object.keys(inputHashes).length === 0) {
    throw new Error('MISSING_SOURCE: Operation requires at least one input file.')
  }

  for (const wp of writeFilePairs) {
    if (wp.resolved in inputHashes) {
      throw new Error('OVERWRITE_REFUSED: Output path cannot overwrite an input file.')
    }
    if (existsSync(wp.resolved)) {
      const st = statSync(wp.resolved, { bigint: true })
      if (inputInodes.has(`${st.dev}:${st.ino}`)) {
        throw new Error('OVERWRITE_REFUSED: Output path refers to the same file as an input.')
      }
    }
  }

  const canonicalArgs = injectExpectedHashes(operation, rewrittenArgs, inputHashes)
  return { canonicalArgs, inputHashes, rawReadPairs: readPairs, rawWriteFilePairs: writeFilePairs, rawWriteDirPairs: writeDirPairs }
}
