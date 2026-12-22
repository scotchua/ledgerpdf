/**
 * Electron Main-Process IPC Module for LedgerPDF Professional PDF Production Platform (Stage 1 hardened).
 *
 * Security invariants:
 * - Every IPC handler verifies `assertTrusted(event)`.
 * - Strict Zod validation per operation (unknown keys refused).
 * - Every nested input path (`items[]`, `files[]`, `documents[]`, `attachment_path`, `watermark.*`,
 *   `embedded_files[]`) is verified against window `(dev, ino)` grants.
 * - Preview runs the real engine dry-run (`production_preview`), hashes EVERY input file, and binds
 *   exact validated args + destination under `previewId`.
 * - Execute REQUIRES a valid `previewId`, refuses altered options/destinations, and re-checks every
 *   input hash before running.
 * - Shared agent-to-desktop handoff queue (`production-handoff.ts`): approving rechecks live approved
 *   roots + all input hashes + non-overwrite, then actually executes the operation!
 */

import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import {
  app,
  ipcMain,
  type Dialog,
  type IpcMainInvokeEvent,
  type OpenDialogOptions,
  type SaveDialogOptions,
  type WebContents
} from 'electron'
import { isPathInsideRoot } from '../shared/agent-roots'
import {
  DEFAULT_PRODUCTION_PREFS,
  PRODUCTION_INSPECT_OPS,
  PRODUCTION_WRITE_OPS,
  extractProductionPaths,
  productionThemeSchema,
  safeProductionError,
  validateProductionInspectArgs,
  validateProductionWriteArgs,
  type ProductionInspectOp,
  type ProductionPreferences,
  type ProductionPreviewToken,
  type ProductionResult,
  type ProductionWriteOp
} from '../shared/production'
import { readProductionHandoffs, writeProductionHandoffs } from '../shared/production-handoff'

export interface ProductionMainDependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; code?: string; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  readApprovedRoots?: () => Promise<string[]>
  defaultDir?: () => Promise<string | undefined>
  hiddenDevTest?: boolean
}

interface FileIdentity {
  canonical: string
  dev: bigint
  ino: bigint
}

interface WindowGrants {
  selectedFiles: Map<string, FileIdentity>
  selectedOutputs: Set<string>
  selectedDirs: Set<string>
}

interface HeldPreview {
  token: ProductionPreviewToken
  senderId: number
  canonicalArgs: Record<string, unknown>
  comparableJson: string
  inputHashes: Record<string, string>
}

function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

export function productionPrefsFilePath(): string {
  return path.join(app.getPath('userData'), 'production-prefs.json')
}

function loadPrefs(): ProductionPreferences {
  try {
    const file = productionPrefsFilePath()
    if (!existsSync(file)) return { ...DEFAULT_PRODUCTION_PREFS }
    const parsed = JSON.parse(readFileSync(file, 'utf-8')) as Partial<ProductionPreferences>
    const themeCheck = productionThemeSchema.safeParse(parsed.theme)
    return {
      theme: themeCheck.success ? themeCheck.data : DEFAULT_PRODUCTION_PREFS.theme,
      recentProfile: typeof parsed.recentProfile === 'string' ? parsed.recentProfile : DEFAULT_PRODUCTION_PREFS.recentProfile,
      recentWorkflow: typeof parsed.recentWorkflow === 'string' ? parsed.recentWorkflow : DEFAULT_PRODUCTION_PREFS.recentWorkflow,
      recentPreflight: typeof parsed.recentPreflight === 'string' ? parsed.recentPreflight : DEFAULT_PRODUCTION_PREFS.recentPreflight
    }
  } catch {
    return { ...DEFAULT_PRODUCTION_PREFS }
  }
}

function savePrefs(prefs: ProductionPreferences): void {
  const file = productionPrefsFilePath()
  mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, JSON.stringify(prefs, null, 2) + '\n', 'utf-8')
}

function stableArgsJson(args: Record<string, unknown>): string {
  const copy: Record<string, unknown> = {}
  for (const key of Object.keys(args).sort()) {
    if (key === 'previewId' || key === 'expected_sha256') continue
    copy[key] = args[key]
  }
  return JSON.stringify(copy)
}

function resolveForRootCheck(target: string): string {
  const abs = path.resolve(target)
  if (existsSync(abs)) return realpathSync(abs)
  const parent = path.dirname(abs)
  return existsSync(parent) ? path.join(realpathSync(parent), path.basename(abs)) : abs
}

export function registerProductionIpc({
  assertTrusted,
  runEngine,
  dialog,
  readApprovedRoots,
  defaultDir,
  hiddenDevTest = false
}: ProductionMainDependencies): void {
  const grantsByWindow = new WeakMap<WebContents, WindowGrants>()
  const heldPreviews = new Map<string, HeldPreview>()
  const cancelFlags = new Map<string, string>()

  function getGrants(sender: WebContents): WindowGrants {
    let g = grantsByWindow.get(sender)
    if (!g) {
      g = { selectedFiles: new Map(), selectedOutputs: new Set(), selectedDirs: new Set() }
      grantsByWindow.set(sender, g)
    }
    return g
  }

  async function recordFileGrant(sender: WebContents, rawPath: string): Promise<{ path: string; name: string; sha256: string }> {
    const canon = await realpath(rawPath)
    const st = await stat(canon, { bigint: true })
    if (!st.isFile()) throw new Error('Selected path is not a regular file.')
    getGrants(sender).selectedFiles.set(canon, { canonical: canon, dev: st.dev, ino: st.ino })
    return { path: canon, name: path.basename(canon), sha256: sha256File(canon) }
  }

  async function assertInputGranted(sender: WebContents, rawPath: string): Promise<string> {
    const canon = await realpath(rawPath)
    const ident = getGrants(sender).selectedFiles.get(canon)
    if (!ident) throw new Error('Source file was not selected in this window.')
    const st = await stat(canon, { bigint: true })
    if (!st.isFile() || st.dev !== ident.dev || st.ino !== ident.ino) {
      getGrants(sender).selectedFiles.delete(canon)
      throw new Error('Source file changed identity after selection.')
    }
    return canon
  }

  async function canonicalizeTarget(rawTarget: string): Promise<string> {
    const resolved = path.resolve(rawTarget)
    const parentCanon = await realpath(path.dirname(resolved))
    return path.join(parentCanon, path.basename(resolved))
  }

  async function assertOutputGranted(sender: WebContents, rawTarget: string, inputPaths: string[]): Promise<string> {
    const canon = await canonicalizeTarget(rawTarget)
    const g = getGrants(sender)
    const insideSelectedDir = [...g.selectedDirs].some((d) => isPathInsideRoot(d, canon))
    if (!g.selectedOutputs.has(canon) && !insideSelectedDir) {
      throw new Error('Output destination was not selected via Save dialog or chosen output folder.')
    }
    if (inputPaths.includes(canon)) {
      throw new Error('Refusing to overwrite an input file in place.')
    }
    return canon
  }

  async function assertDirGranted(sender: WebContents, rawDir: string): Promise<string> {
    const canon = await realpath(rawDir)
    if (!getGrants(sender).selectedDirs.has(canon)) {
      throw new Error('Output folder was not selected in this window.')
    }
    return canon
  }

  ipcMain.handle('production:chooseFile', async (event) => {
    assertTrusted(event)
    let chosen: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_PRODUCTION_FILE) {
      chosen = process.env.WPT_DEV_PRODUCTION_FILE
    } else {
      const start = defaultDir ? await defaultDir() : undefined
      const opts: OpenDialogOptions = {
        title: 'Choose a PDF for Document Production',
        properties: ['openFile'],
        filters: [{ name: 'PDF Documents', extensions: ['pdf'] }],
        ...(start ? { defaultPath: start } : {})
      }
      const res = await dialog.showOpenDialog(opts)
      if (!res.canceled && res.filePaths[0]) chosen = res.filePaths[0]
    }
    if (!chosen) return null
    return await recordFileGrant(event.sender, chosen)
  })

  ipcMain.handle('production:chooseFiles', async (event) => {
    assertTrusted(event)
    let chosen: string[] = []
    if (hiddenDevTest && process.env.WPT_DEV_PRODUCTION_FILES) {
      chosen = JSON.parse(process.env.WPT_DEV_PRODUCTION_FILES) as string[]
    } else {
      const start = defaultDir ? await defaultDir() : undefined
      const opts: OpenDialogOptions = {
        title: 'Choose PDFs for Assembly or Batch Workflows',
        properties: ['openFile', 'multiSelections'],
        filters: [{ name: 'PDF Documents', extensions: ['pdf'] }],
        ...(start ? { defaultPath: start } : {})
      }
      const res = await dialog.showOpenDialog(opts)
      if (!res.canceled) chosen = res.filePaths
    }
    const out: Array<{ path: string; name: string; sha256: string }> = []
    for (const f of chosen) {
      out.push(await recordFileGrant(event.sender, f))
    }
    return out
  })

  ipcMain.handle('production:chooseSave', async (event, payload?: { suggestedName?: string; sourcePath?: string }) => {
    assertTrusted(event)
    let chosen: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_PRODUCTION_SAVE) {
      chosen = process.env.WPT_DEV_PRODUCTION_SAVE
    } else {
      const opts: SaveDialogOptions = {
        title: 'Choose Separate Output PDF',
        defaultPath: payload?.suggestedName || 'production-output.pdf',
        filters: [{ name: 'PDF Documents', extensions: ['pdf'] }]
      }
      const res = await dialog.showSaveDialog(opts)
      if (!res.canceled && res.filePath) chosen = res.filePath
    }
    if (!chosen) return null
    const canon = await canonicalizeTarget(chosen)
    if (payload?.sourcePath) {
      try {
        const srcCanon = await realpath(payload.sourcePath)
        if (srcCanon === canon) throw new Error('Choose a separate output path; originals are never overwritten.')
      } catch (err) {
        if (err instanceof Error && err.message.includes('separate output path')) throw err
      }
    }
    getGrants(event.sender).selectedOutputs.add(canon)
    return { path: canon, name: path.basename(canon), exists: existsSync(canon) }
  })

  ipcMain.handle('production:chooseDir', async (event) => {
    assertTrusted(event)
    let chosen: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_PRODUCTION_DIR) {
      chosen = process.env.WPT_DEV_PRODUCTION_DIR
    } else {
      const res = await dialog.showOpenDialog({
        title: 'Choose Output Folder',
        properties: ['openDirectory', 'createDirectory']
      })
      if (!res.canceled && res.filePaths[0]) chosen = res.filePaths[0]
    }
    if (!chosen) return null
    mkdirSync(chosen, { recursive: true })
    const canon = await realpath(chosen)
    getGrants(event.sender).selectedDirs.add(canon)
    return { path: canon, name: path.basename(canon) }
  })

  ipcMain.handle('production:inspect', async (event, operation: string, args: Record<string, unknown> = {}): Promise<ProductionResult> => {
    assertTrusted(event)
    if (!(PRODUCTION_INSPECT_OPS as readonly string[]).includes(operation)) {
      return { ok: false, code: 'UNKNOWN_OPERATION', error: `Unsupported inspection operation: ${operation}` }
    }
    const op = operation as ProductionInspectOp
    try {
      const validated = validateProductionInspectArgs(op, args)
      const extracted = extractProductionPaths(validated)
      for (const r of extracted.readFiles) {
        await assertInputGranted(event.sender, r)
      }
      const cmd: Record<string, unknown> = { ...validated, cmd: op }
      if (op !== 'production_workflows_list') {
        cmd.path = await assertInputGranted(event.sender, String(validated.path))
      }
      const res = await runEngine(cmd)
      if (!res.ok) return { ok: false, code: res.code, error: safeProductionError(res.error) }
      return { ok: true, result: res.result as Record<string, unknown> }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    }
  })

  ipcMain.handle('production:preview', async (event, operation: string, args: Record<string, unknown> = {}): Promise<ProductionResult<ProductionPreviewToken>> => {
    assertTrusted(event)
    if (!(PRODUCTION_WRITE_OPS as readonly string[]).includes(operation)) {
      return { ok: false, code: 'UNKNOWN_OPERATION', error: `Unsupported write operation: ${operation}` }
    }
    const op = operation as ProductionWriteOp
    try {
      const validated = validateProductionWriteArgs(op, args)
      const extracted = extractProductionPaths(validated)
      const checkedInputs: string[] = []
      for (const r of extracted.readFiles) {
        checkedInputs.push(await assertInputGranted(event.sender, r))
      }
      for (const w of extracted.writeFiles) {
        await assertOutputGranted(event.sender, w, checkedInputs)
      }
      for (const d of extracted.writeDirs) {
        await assertDirGranted(event.sender, d)
      }

      const enginePrev = await runEngine({ ...validated, cmd: 'production_preview', operation: op })
      if (!enginePrev.ok || !enginePrev.result) {
        return { ok: false, code: enginePrev.code, error: safeProductionError(enginePrev.error) }
      }
      const pData = enginePrev.result as {
        inputHashes: Record<string, string>
        destination: string
        willChange: string[]
        potentialLosses: string[]
      }
      const srcPath = typeof validated.path === 'string' ? await realpath(validated.path) : (checkedInputs[0] ?? '')
      const sourceSha256 = (srcPath && pData.inputHashes[srcPath]) || Object.values(pData.inputHashes)[0] || ''
      const previewId = `pprev_${randomUUID()}`
      const token: ProductionPreviewToken = {
        previewId,
        operation: op,
        sourcePath: srcPath,
        sourceSha256,
        outputPath: typeof validated.output === 'string' ? validated.output : '',
        destination: pData.destination,
        inputHashes: pData.inputHashes,
        willChange: pData.willChange ?? [],
        potentialLosses: pData.potentialLosses ?? [],
        paramsSummary: Object.keys(validated).filter((k) => k !== 'path' && k !== 'output' && k !== 'output_dir').join(', ') || 'defaults',
        createdAt: new Date().toISOString()
      }
      heldPreviews.set(previewId, {
        token,
        senderId: event.sender.id,
        canonicalArgs: validated,
        comparableJson: stableArgsJson(validated),
        inputHashes: pData.inputHashes
      })
      return { ok: true, result: token }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    }
  })

  ipcMain.handle('production:execute', async (event, operation: string, args: Record<string, unknown> = {}, taskId?: string): Promise<ProductionResult> => {
    assertTrusted(event)
    if (!(PRODUCTION_WRITE_OPS as readonly string[]).includes(operation)) {
      return { ok: false, code: 'UNKNOWN_OPERATION', error: `Unsupported operation: ${operation}` }
    }
    const op = operation as ProductionWriteOp
    try {
      const previewId = typeof args.previewId === 'string' ? args.previewId : ''
      if (!previewId) {
        return { ok: false, code: 'PREVIEW_REQUIRED', error: 'Run preview before executing a production write.' }
      }
      const held = heldPreviews.get(previewId)
      if (!held || held.senderId !== event.sender.id || held.token.operation !== op) {
        return { ok: false, code: 'INVALID_PREVIEW', error: 'Preview token is invalid or expired.' }
      }
      const withoutPreview = { ...args }
      delete withoutPreview.previewId
      const validated = validateProductionWriteArgs(op, withoutPreview)
      if (stableArgsJson(validated) !== held.comparableJson) {
        heldPreviews.delete(previewId)
        return { ok: false, code: 'PREVIEW_MISMATCH', error: 'Options or destination changed after preview. Preview again.' }
      }

      // Re-verify grants & every bound input SHA-256 hash
      const extracted = extractProductionPaths(held.canonicalArgs)
      const checkedInputs: string[] = []
      for (const r of extracted.readFiles) {
        checkedInputs.push(await assertInputGranted(event.sender, r))
      }
      for (const w of extracted.writeFiles) {
        await assertOutputGranted(event.sender, w, checkedInputs)
      }
      for (const d of extracted.writeDirs) {
        await assertDirGranted(event.sender, d)
      }
      for (const [filePath, expectedHash] of Object.entries(held.inputHashes)) {
        if (sha256File(filePath).toLowerCase() !== expectedHash.toLowerCase()) {
          heldPreviews.delete(previewId)
          return { ok: false, code: 'SOURCE_CHANGED', error: `Source file changed after preview: ${path.basename(filePath)}` }
        }
      }
      heldPreviews.delete(previewId)

      const cmd: Record<string, unknown> = { ...held.canonicalArgs, cmd: op }
      if (typeof held.canonicalArgs.path === 'string') {
        const canon = await realpath(held.canonicalArgs.path)
        cmd.expected_sha256 = held.inputHashes[canon]
      }
      if (op === 'production_workflow_run') {
        cmd.expected_sha256s = { ...held.inputHashes }
      }
      if (taskId) {
        const flagFile = path.join(app.getPath('temp'), `ledgerpdf-cancel-${taskId.replace(/[^a-zA-Z0-9_-]/g, '')}.flag`)
        cancelFlags.set(taskId, flagFile)
        if (op === 'production_workflow_run') cmd.cancel_flag_path = flagFile
      }
      try {
        const res = await runEngine(cmd)
        if (!res.ok) return { ok: false, code: res.code, error: safeProductionError(res.error) }
        return { ok: true, result: res.result as Record<string, unknown> }
      } finally {
        if (taskId) cancelFlags.delete(taskId)
      }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    }
  })

  ipcMain.handle('production:cancel', async (event, taskId: string) => {
    assertTrusted(event)
    const flag = cancelFlags.get(taskId)
    if (flag) {
      try { writeFileSync(flag, 'cancel\n', 'utf-8') } catch { /* ignore */ }
      return { ok: true, cancelled: true }
    }
    return { ok: true, cancelled: false }
  })

  ipcMain.handle('production:prefsGet', async (event) => {
    assertTrusted(event)
    return loadPrefs()
  })

  ipcMain.handle('production:prefsSet', async (event, partial: Partial<ProductionPreferences>) => {
    assertTrusted(event)
    const current = loadPrefs()
    const next: ProductionPreferences = {
      theme: productionThemeSchema.safeParse(partial.theme).success ? (partial.theme as ProductionPreferences['theme']) : current.theme,
      recentProfile: typeof partial.recentProfile === 'string' ? partial.recentProfile : current.recentProfile,
      recentWorkflow: typeof partial.recentWorkflow === 'string' ? partial.recentWorkflow : current.recentWorkflow,
      recentPreflight: typeof partial.recentPreflight === 'string' ? partial.recentPreflight : current.recentPreflight
    }
    savePrefs(next)
    return next
  })

  ipcMain.handle('production:handoffList', async (event) => {
    assertTrusted(event)
    return readProductionHandoffs()
  })

  ipcMain.handle('production:handoffResolve', async (event, id: string, decision: 'approved' | 'rejected', note?: string) => {
    assertTrusted(event)
    const items = readProductionHandoffs()
    const target = items.find((i) => i.id === id)
    if (!target) return { ok: false, error: 'Handoff proposal not found.' }
    if (target.status !== 'pending') return { ok: false, error: 'Proposal has already been resolved.' }

    if (decision === 'rejected') {
      target.status = 'rejected'
      target.resolvedAt = new Date().toISOString()
      if (note) target.resolutionNote = note.slice(0, 300)
      writeProductionHandoffs(items)
      return { ok: true, item: target }
    }

    // Human approved: re-validate schema, live approved roots, every input hash, non-overwrite, then execute!
    try {
      const validated = validateProductionWriteArgs(target.operation, target.params)
      const extracted = extractProductionPaths(validated)
      const roots = readApprovedRoots ? await readApprovedRoots() : []
      if (!roots.length) {
        throw new Error('No approved agent folders are configured.')
      }
      const assertInRoots = (raw: string, label: string): string => {
        const resolved = resolveForRootCheck(raw)
        if (!roots.some((r) => isPathInsideRoot(r, resolved))) {
          throw new Error(`${label} is outside approved folders.`)
        }
        return resolved
      }
      const readSet = new Set<string>()
      for (const r of extracted.readFiles) readSet.add(assertInRoots(r, 'Input file'))
      for (const w of extracted.writeFiles) {
        const rw = assertInRoots(w, 'Output file')
        if (readSet.has(rw)) throw new Error('Refusing to overwrite an input file.')
        if (existsSync(rw)) throw new Error(`Output file already exists: ${path.basename(rw)}`)
      }
      for (const d of extracted.writeDirs) assertInRoots(d, 'Output folder')

      for (const [fp, expectedHash] of Object.entries(target.inputHashes ?? {})) {
        if (!existsSync(fp) || sha256File(fp).toLowerCase() !== expectedHash.toLowerCase()) {
          throw new Error(`Input file changed since proposal: ${path.basename(fp)}`)
        }
      }

      const cmd: Record<string, unknown> = { ...validated, cmd: target.operation }
      if (typeof validated.path === 'string' && target.inputHashes?.[path.resolve(validated.path)]) {
        cmd.expected_sha256 = target.inputHashes[path.resolve(validated.path)]
      }
      if (target.operation === 'production_workflow_run') {
        cmd.expected_sha256s = { ...target.inputHashes }
      }
      const res = await runEngine(cmd)
      target.resolvedAt = new Date().toISOString()
      if (note) target.resolutionNote = note.slice(0, 300)
      if (!res.ok) {
        target.status = 'failed'
        target.resolutionNote = safeProductionError(res.error)
        writeProductionHandoffs(items)
        return { ok: false, error: target.resolutionNote, item: target }
      }
      target.status = 'executed'
      target.executionResult = res.result as Record<string, unknown>
      writeProductionHandoffs(items)
      return { ok: true, item: target, result: res.result }
    } catch (err) {
      target.status = 'failed'
      target.resolvedAt = new Date().toISOString()
      target.resolutionNote = safeProductionError(err)
      writeProductionHandoffs(items)
      return { ok: false, error: target.resolutionNote, item: target }
    }
  })
}
