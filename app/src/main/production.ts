/**
 * Electron Main-Process IPC Module for LedgerPDF Professional PDF Production Platform (Stage 1 Round 2).
 *
 * Security invariants (S1/S2/S3/S5/S6/S7/S8):
 * - Every IPC handler verifies `assertTrusted(event)` and refuses relative paths.
 * - Single resolved file list decides everything: `canonicalizeAndHashOperation` resolves EVERY
 *   nested input to its real path, hashes its bytes, rewrites arguments, and sends `authorized_inputs`
 *   and `approved_output_roots` to the engine.
 * - Symlinks & dangling links are refused on Save/Dir selection, preview, execute, and handoff approval.
 * - Desktop `production:execute` requires `confirmLosses: true` when `potentialLosses.length > 0`,
 *   rechecks every raw path + hash, and consumes `previewId` BEFORE executing (one-time use).
 * - Handoff queue (`production:handoffList` & `production:handoffResolve`):
 *   - Enforces 7-day proposal expiry.
 *   - Desktop independently computes fresh preview & losses (never trusting stored JSON text).
 *   - Holds an approval digest of exactly what it displayed and refuses approval if the stored
 *     proposal differs (`PROPOSAL_TAMPERED`).
 *   - Atomically locks, rereads, claims (`status: 'running'`) BEFORE executing so each proposal
 *     runs at most once and concurrently added proposals are never lost.
 */

import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { randomUUID } from 'node:crypto'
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
  isAbsolutePath,
  productionThemeSchema,
  rewriteProductionPaths,
  safeProductionError,
  validateProductionInspectArgs,
  type PathPair,
  type ProductionHandoffItem,
  type ProductionHandoffView,
  type ProductionInspectOp,
  type ProductionPreferences,
  type ProductionPreviewToken,
  type ProductionResult,
  type ProductionWriteOp
} from '../shared/production'
import {
  canonicalProposalDigest,
  getPidStartTime,
  isHandoffExpired,
  mutateProductionHandoffs,
  readProductionHandoffsStrict,
  reconcileInterruptedHandoffs
} from '../shared/production-handoff'
import {
  canonicalizeAndHashOperation,
  resolveApprovedOutputPath,
  resolveApprovedReadFile,
  sha256File
} from '../shared/production-paths'
import {
  authorizeNativeOriginal,
  isApplicationPrivateOriginal,
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

export interface ProductionMainDependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (
    command: unknown,
    opts?: { signal?: AbortSignal; checkpointPath?: string; outputPaths?: string[] }
  ) => Promise<{
    ok: boolean
    code?: string
    error?: string
    result?: unknown
    alreadyFinished?: boolean
    forcedStop?: boolean
    leftoverFiles?: string[]
    warning?: string
  }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  readApprovedRoots?: () => Promise<string[]>
  defaultDir?: () => Promise<string | undefined>
  hiddenDevTest?: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
}

interface FileIdentity {
  canonical: string
  dev: bigint
  ino: bigint
  openOriginal?: VerifiedOpenDocument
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
  rawReadPairs: PathPair[]
  rawWriteFilePairs: PathPair[]
  rawWriteDirPairs: PathPair[]
  outputRoots: string[]
  resumeEnabled: boolean
  startOverEnabled: boolean
  checkpointPath?: string
}

interface ShownHandoffSnapshot {
  approvalDigest: string
  canonicalArgs: Record<string, unknown>
  freshInputHashes: Record<string, string>
  freshDestination: string
  freshWillChange: string[]
  freshLosses: string[]
  freshWarnings: string[]
  freshStepErrors: string[]
  freshRequiredConfirmations: string[]
  proposedAt: string
  reason: string
  operation: ProductionWriteOp
  resumeEnabled: boolean
  startOverEnabled: boolean
  checkpointPath?: string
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
    if (key === 'previewId' || key === 'expected_sha256' || key === 'confirmLosses') continue
    copy[key] = args[key]
  }
  return JSON.stringify(copy)
}

function hashesEqual(a: Record<string, string> | undefined, b: Record<string, string> | undefined): boolean {
  if (!a || !b) return false
  const ka = Object.keys(a).sort()
  const kb = Object.keys(b).sort()
  if (ka.length === 0 || ka.length !== kb.length) return false
  return ka.every((k, i) => k === kb[i] && a[k].toLowerCase() === b[k].toLowerCase())
}

export function registerProductionIpc({
  assertTrusted,
  runEngine,
  dialog,
  readApprovedRoots,
  defaultDir,
  hiddenDevTest = false,
  authorizeOriginal,
  isActiveWorkingCopy
}: ProductionMainDependencies): void {
  const grantsByWindow = new WeakMap<WebContents, WindowGrants>()
  const choices = new WeakMap<WebContents, number>()
  const heldPreviews = new Map<string, HeldPreview>()
  const shownHandoffs = new Map<string, ShownHandoffSnapshot>()
  const cancelFlags = new Map<string, string>()
  const cancelledTasks = new Set<string>()
  const activeTasks = new Map<string, { controller: AbortController; flagFile?: string; done: Promise<void>; outcome?: { alreadyFinished?: boolean; forcedStop?: boolean; leftoverFiles?: string[]; error?: string } }>()

  function getGrants(sender: WebContents): WindowGrants {
    let g = grantsByWindow.get(sender)
    if (!g) {
      g = { selectedFiles: new Map(), selectedOutputs: new Set(), selectedDirs: new Set() }
      grantsByWindow.set(sender, g)
    }
    return g
  }

  function allowedOutputRootsForWindow(sender: WebContents): string[] {
    const g = getGrants(sender)
    const set = new Set<string>(g.selectedDirs)
    for (const outFile of g.selectedOutputs) {
      set.add(path.dirname(outFile))
    }
    return [...set]
  }

  async function recordFileGrant(sender: WebContents, rawPath: string): Promise<{ path: string; name: string; sha256: string }> {
    if (!isAbsolutePath(rawPath)) throw new Error('RELATIVE_PATH: Selected file path must be absolute.')
    const canon = await realpath(rawPath)
    if (isApplicationPrivateOriginal(rawPath, canon, isActiveWorkingCopy)) {
      throw new Error('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
    }
    const st = await stat(canon, { bigint: true })
    if (!st.isFile()) throw new Error('Selected path is not a regular file.')
    getGrants(sender).selectedFiles.set(canon, { canonical: canon, dev: st.dev, ino: st.ino })
    return { path: canon, name: path.basename(canon), sha256: sha256File(canon) }
  }

  function assertInputGrantedSync(sender: WebContents, rawPath: string): string {
    if (!isAbsolutePath(rawPath)) throw new Error('RELATIVE_PATH: Input path must be absolute.')
    const lst = lstatSync(rawPath)
    if (lst.isSymbolicLink() && !existsSync(rawPath)) {
      throw new Error('DANGLING_SYMLINK: Source symlink target does not exist.')
    }
    const canon = realpathSync(rawPath)
    const ident = getGrants(sender).selectedFiles.get(canon)
    if (!ident) throw new Error('Source file was not selected in this window.')
    const st = lstatSync(canon, { bigint: true })
    if (!st.isFile() || st.dev !== ident.dev || st.ino !== ident.ino) {
      getGrants(sender).selectedFiles.delete(canon)
      throw new Error('Source file changed identity after selection.')
    }
    if (ident.openOriginal) {
      let ok = false
      try {
        ok =
          Boolean(authorizeOriginal) &&
          authorizeNativeOriginal(ident.openOriginal.chosen, authorizeOriginal!) === ident.openOriginal.canonical &&
          !isApplicationPrivateOriginal(ident.openOriginal.chosen, canon, isActiveWorkingCopy) &&
          sha256File(canon).toLowerCase() === ident.openOriginal.sha256
      } catch {
        ok = false
      }
      if (!ok) {
        getGrants(sender).selectedFiles.delete(canon)
        throw new Error('The original PDF changed or was replaced. Choose the PDF yourself.')
      }
    }
    return canon
  }

  function assertOutputGrantedSync(
    sender: WebContents,
    rawTarget: string,
    opts: { allowExistingRegularFile?: boolean } = {}
  ): string {
    const g = getGrants(sender)
    const roots = allowedOutputRootsForWindow(sender)
    const canon = resolveApprovedOutputPath(rawTarget, roots, 'file', {
      allowExistingRegularFile: opts.allowExistingRegularFile
    })
    const insideSelectedDir = [...g.selectedDirs].some((d) => isPathInsideRoot(d, canon))
    if (!g.selectedOutputs.has(canon) && !insideSelectedDir) {
      throw new Error('Output destination was not selected via Save dialog or chosen output folder.')
    }
    return canon
  }

  function assertDirGrantedSync(sender: WebContents, rawDir: string): string {
    const g = getGrants(sender)
    const canon = resolveApprovedOutputPath(rawDir, [...g.selectedDirs], 'dir', { allowExistingDirSymlink: true })
    if (!g.selectedDirs.has(canon)) {
      throw new Error('Output folder was not selected in this window.')
    }
    return canon
  }

  ipcMain.handle('production:chooseFile', async (event) => {
    assertTrusted(event)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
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
    assertTrusted(event)
    if (choices.get(event.sender) !== choice) throw new Error('The PDF selection changed. Choose it again.')
    return await recordFileGrant(event.sender, chosen)
  })

  ipcMain.handle('production:openOriginal', async (event, raw: unknown) => {
    assertTrusted(event)
    const request = parseOpenDocumentOriginalRequest(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const verified = await verifyOpenDocumentOriginal(request, {
      authorizeOriginal,
      isActiveWorkingCopy
    })
    await reverifyOpenDocumentOriginal(verified, {
      authorizeOriginal,
      isActiveWorkingCopy
    })
    assertTrusted(event)
    if (choices.get(event.sender) !== choice) throw new Error('The PDF selection changed. Choose it again.')
    // Read-only grant for this single file only — never grants an output file or folder.
    getGrants(event.sender).selectedFiles.set(verified.canonical, {
      canonical: verified.canonical,
      dev: verified.dev,
      ino: verified.ino,
      openOriginal: verified
    })
    return { path: verified.canonical, name: path.basename(verified.chosen), sha256: verified.sha256 }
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
    if (!isAbsolutePath(chosen)) throw new Error('RELATIVE_PATH: Save path must be absolute.')
    const parentCanon = realpathSync(path.dirname(path.resolve(chosen)))
    const canon = resolveApprovedOutputPath(path.join(parentCanon, path.basename(chosen)), [parentCanon], 'file', {
      allowExistingRegularFile: true
    })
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
    if (!isAbsolutePath(chosen)) throw new Error('RELATIVE_PATH: Output folder path must be absolute.')
    // R6: Refuse dangling symlinks, allow existing directory symlink after resolving in full
    try {
      const lst = lstatSync(chosen)
      if (lst.isSymbolicLink() && !existsSync(chosen)) {
        throw new Error('DANGLING_SYMLINK: Output folder is a dangling symlink.')
      }
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
    }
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
      const { rewrittenArgs, readPairs } = rewriteProductionPaths(validated, {
        mapRead: (raw) => assertInputGrantedSync(event.sender, raw),
        mapWriteFile: (raw) => assertOutputGrantedSync(event.sender, raw),
        mapWriteDir: (raw) => assertDirGrantedSync(event.sender, raw)
      })
      const authorizedInputs: Record<string, string> = {}
      for (const pair of readPairs) {
        if (!(pair.resolved in authorizedInputs)) authorizedInputs[pair.resolved] = sha256File(pair.resolved)
      }
      const cmd: Record<string, unknown> = {
        ...rewrittenArgs,
        cmd: op,
        ...(Object.keys(authorizedInputs).length ? { authorized_inputs: authorizedInputs } : {})
      }
      const res = await runEngine(cmd)
      if (!res.ok) return { ok: false, code: res.code, error: safeProductionError(res.error) }
      return { ok: true, result: res.result as Record<string, unknown> }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    }
  })

  ipcMain.handle('production:preview', async (event, operation: string, args: Record<string, unknown> = {}, taskId?: string): Promise<ProductionResult<ProductionPreviewToken>> => {
    assertTrusted(event)
    if (!(PRODUCTION_WRITE_OPS as readonly string[]).includes(operation)) {
      return { ok: false, code: 'UNKNOWN_OPERATION', error: `Unsupported write operation: ${operation}` }
    }
    const op = operation as ProductionWriteOp
    let taskController: AbortController | undefined
    let resolveTaskDone: (() => void) | undefined
    if (taskId) {
      // V2: Forget any stale cancelled flag when a brand-new run starts with this taskId.
      cancelledTasks.delete(taskId)
      taskController = new AbortController()
      const done = new Promise<void>((res) => { resolveTaskDone = res })
      activeTasks.set(taskId, { controller: taskController, done })
    }
    try {
      const resumeEnabled = op === 'production_workflow_run' && args.resume === true
      const startOverEnabled = op === 'production_workflow_run' && args.start_over === true
      const { canonicalArgs, inputHashes, rawReadPairs, rawWriteFilePairs, rawWriteDirPairs } = canonicalizeAndHashOperation(
        op,
        args,
        {
          resolveRead: (raw) => assertInputGrantedSync(event.sender, raw),
          resolveWriteFile: (raw, key) =>
            assertOutputGrantedSync(event.sender, raw, { allowExistingRegularFile: key === 'checkpoint_path' && (resumeEnabled || startOverEnabled) }),
          resolveWriteDir: (raw) => assertDirGrantedSync(event.sender, raw)
        }
      )
      const outputRoots = allowedOutputRootsForWindow(event.sender)
      const enginePrev = await runEngine(
        {
          ...canonicalArgs,
          cmd: 'production_preview',
          operation: op,
          authorized_inputs: inputHashes,
          approved_output_roots: outputRoots
        },
        taskController ? { signal: taskController.signal } : undefined
      )
      if (taskId && (cancelledTasks.has(taskId) || taskController?.signal.aborted)) {
        return { ok: false, code: 'CANCELLED', error: 'Operation cancelled by user.' }
      }
      if (!enginePrev.ok || !enginePrev.result) {
        return { ok: false, code: enginePrev.code, error: safeProductionError(enginePrev.error) }
      }
      const pData = enginePrev.result as {
        inputHashes: Record<string, string>
        destination: string
        willChange: string[]
        potentialLosses: string[]
        warnings?: string[]
        stepErrors?: string[]
        requiredConfirmations?: string[]
        checkpointPath?: string
        existingJobCheckpoint?: { path: string; completedCount: number; totalInputs: number; corrupt?: boolean; error?: string }
        lossInventory?: Record<string, unknown>
      }
      const srcPath = typeof canonicalArgs.path === 'string' ? canonicalArgs.path : (Object.keys(inputHashes)[0] ?? '')
      const sourceSha256 = (srcPath && inputHashes[srcPath]) || Object.values(inputHashes)[0] || ''
      const previewId = `pprev_${randomUUID()}`
      const token: ProductionPreviewToken = {
        previewId,
        operation: op,
        sourcePath: srcPath,
        sourceSha256,
        outputPath: typeof canonicalArgs.output === 'string' ? canonicalArgs.output : '',
        destination: pData.destination,
        inputHashes,
        willChange: pData.willChange ?? [],
        potentialLosses: pData.potentialLosses ?? [],
        warnings: pData.warnings ?? [],
        stepErrors: pData.stepErrors ?? [],
        requiredConfirmations: pData.requiredConfirmations ?? [],
        ...(pData.checkpointPath ? { checkpointPath: pData.checkpointPath } : {}),
        ...(pData.existingJobCheckpoint ? { existingJobCheckpoint: pData.existingJobCheckpoint } : {}),
        ...(pData.lossInventory ? { lossInventory: pData.lossInventory } : {}),
        paramsSummary: Object.keys(canonicalArgs).filter((k) => k !== 'path' && k !== 'output' && k !== 'output_dir').join(', ') || 'defaults',
        createdAt: new Date().toISOString()
      }
      heldPreviews.set(previewId, {
        token,
        senderId: event.sender.id,
        canonicalArgs,
        comparableJson: stableArgsJson(canonicalArgs),
        inputHashes,
        rawReadPairs,
        rawWriteFilePairs,
        rawWriteDirPairs,
        outputRoots,
        resumeEnabled,
        startOverEnabled
      })
      return { ok: true, result: token }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    } finally {
      if (taskId) {
        activeTasks.delete(taskId)
        resolveTaskDone?.()
      }
    }
  })

  ipcMain.handle('production:execute', async (event, operation: string, args: Record<string, unknown> = {}, taskId?: string): Promise<ProductionResult> => {
    assertTrusted(event)
    if (!(PRODUCTION_WRITE_OPS as readonly string[]).includes(operation)) {
      return { ok: false, code: 'UNKNOWN_OPERATION', error: `Unsupported operation: ${operation}` }
    }
    if (taskId && cancelledTasks.has(taskId)) {
      cancelledTasks.delete(taskId)
      return { ok: false, code: 'CANCELLED', error: 'Operation cancelled by user.' }
    }
    const op = operation as ProductionWriteOp
    try {
      const previewId = typeof args.previewId === 'string' ? args.previewId : ''
      if (!previewId) {
        return { ok: false, code: 'PREVIEW_REQUIRED', error: 'Run preview before executing a production write.' }
      }
      const held = heldPreviews.get(previewId)
      if (!held || held.senderId !== event.sender.id || held.token.operation !== op) {
        return { ok: false, code: 'INVALID_PREVIEW', error: 'Preview token is invalid or already used.' }
      }

      // S6: Require explicit confirmation when preview detected any real losses
      const confirmLosses = args.confirmLosses === true
      if (held.token.potentialLosses.length > 0 && !confirmLosses) {
        return {
          ok: false,
          code: 'LOSS_CONFIRMATION_REQUIRED',
          error: `Confirm ${held.token.potentialLosses.length} reported content loss(es) before writing.`
        }
      }
      // N2: Require explicit confirmation when preview detected mark text overlap.
      const needsOverlapConfirm = (held.token.requiredConfirmations ?? []).includes('confirm_overlap')
      if (needsOverlapConfirm && !confirmLosses) {
        return {
          ok: false,
          code: 'OVERLAP_CONFIRMATION_REQUIRED',
          error: 'Confirm reported mark text overlap warning(s) before writing.'
        }
      }

      // Re-canonicalize incoming args (without previewId/confirmLosses) and verify exact match
      const withoutControl = { ...args }
      delete withoutControl.previewId
      delete withoutControl.confirmLosses
      const checkArgs = canonicalizeAndHashOperation(op, withoutControl, {
        resolveRead: (raw) => assertInputGrantedSync(event.sender, raw),
        resolveWriteFile: (raw, key) =>
          assertOutputGrantedSync(event.sender, raw, { allowExistingRegularFile: key === 'checkpoint_path' && (held.resumeEnabled || held.startOverEnabled) }),
        resolveWriteDir: (raw) => assertDirGrantedSync(event.sender, raw)
      })
      if (stableArgsJson(checkArgs.canonicalArgs) !== held.comparableJson) {
        heldPreviews.delete(previewId)
        return { ok: false, code: 'PREVIEW_MISMATCH', error: 'Options or destination changed after preview. Preview again.' }
      }

      // One-time use: consume previewId BEFORE calling engine
      heldPreviews.delete(previewId)

      // Recheck every raw path & every bound SHA-256 hash
      for (const pair of held.rawReadPairs) {
        const live = assertInputGrantedSync(event.sender, pair.raw)
        if (live !== pair.resolved) {
          return { ok: false, code: 'PATH_CHANGED', error: `Input path changed after preview: ${path.basename(pair.raw)}` }
        }
      }
      for (const pair of held.rawWriteFilePairs) {
        // R3: Compare resolved path with resolved canonical checkpoint_path
        const live = assertOutputGrantedSync(event.sender, pair.raw, {
          allowExistingRegularFile: (held.resumeEnabled || held.startOverEnabled) && pair.resolved === held.canonicalArgs.checkpoint_path
        })
        if (live !== pair.resolved) {
          return { ok: false, code: 'PATH_CHANGED', error: `Output path changed after preview: ${path.basename(pair.raw)}` }
        }
      }
      for (const pair of held.rawWriteDirPairs) {
        const live = assertDirGrantedSync(event.sender, pair.raw)
        if (live !== pair.resolved) {
          return { ok: false, code: 'PATH_CHANGED', error: `Output folder changed after preview: ${path.basename(pair.raw)}` }
        }
      }
      for (const [filePath, expectedHash] of Object.entries(held.inputHashes)) {
        if (sha256File(filePath).toLowerCase() !== expectedHash.toLowerCase()) {
          return { ok: false, code: 'SOURCE_CHANGED', error: `Source file changed after preview: ${path.basename(filePath)}` }
        }
      }

      const cmd: Record<string, unknown> = {
        ...held.canonicalArgs,
        cmd: op,
        authorized_inputs: held.inputHashes,
        approved_output_roots: held.outputRoots
      }
      let taskController: AbortController | undefined
      let resolveTaskDone: (() => void) | undefined
      let taskEntry: { controller: AbortController; flagFile?: string; done: Promise<void>; outcome?: { alreadyFinished?: boolean; forcedStop?: boolean; leftoverFiles?: string[]; error?: string } } | undefined
      if (taskId) {
        const flagFile = path.join(app.getPath('temp'), `ledgerpdf-cancel-${taskId.replace(/[^a-zA-Z0-9_-]/g, '')}.flag`)
        cancelFlags.set(taskId, flagFile)
        if (op === 'production_workflow_run') cmd.cancel_flag_path = flagFile
        // W6: Track EVERY production operation with an AbortController so Cancel stops all ops cleanly!
        taskController = new AbortController()
        const done = new Promise<void>((res) => { resolveTaskDone = res })
        taskEntry = { controller: taskController, flagFile, done }
        activeTasks.set(taskId, taskEntry)
      }
      try {
        const outPaths = held.token.outputPath ? [held.token.outputPath] : []
        const res = await runEngine(cmd, {
          ...(taskController ? { signal: taskController.signal } : {}),
          ...(held.token.checkpointPath ? { checkpointPath: held.token.checkpointPath } : {}),
          ...(outPaths.length ? { outputPaths: outPaths } : {})
        })
        if (taskEntry) {
          taskEntry.outcome = {
            alreadyFinished: res.alreadyFinished,
            forcedStop: res.forcedStop,
            leftoverFiles: res.leftoverFiles,
            error: res.ok ? undefined : res.error
          }
        }
        if (!res.ok) {
          return {
            ok: false,
            code: res.code,
            error: safeProductionError(res.error),
            ...(res.forcedStop ? { forcedStop: true, leftoverFiles: res.leftoverFiles ?? [] } : {})
          }
        }
        return {
          ok: true,
          result: res.result as Record<string, unknown>,
          ...(res.alreadyFinished ? { alreadyFinished: true, warning: res.warning } : {})
        }
      } finally {
        if (taskId) {
          cancelFlags.delete(taskId)
          cancelledTasks.delete(taskId)
          activeTasks.delete(taskId)
          resolveTaskDone?.()
        }
      }
    } catch (err) {
      return { ok: false, error: safeProductionError(err) }
    }
  })

  ipcMain.handle('production:cancel', async (event, taskId: string) => {
    assertTrusted(event)
    const entry = activeTasks.get(taskId)
    const flag = entry?.flagFile ?? cancelFlags.get(taskId)
    // V2: Only record cancelledTasks for an actually known/active run.
    if (taskId && (entry || flag)) cancelledTasks.add(taskId)
    if (flag) {
      try { writeFileSync(flag, 'cancel\n', 'utf-8') } catch { /* ignore */ }
    }
    if (entry) {
      entry.controller.abort()
      await Promise.race([
        entry.done,
        new Promise<void>((res) => setTimeout(res, 4000))
      ])
      const oc = entry.outcome
      if (oc?.alreadyFinished) {
        return { ok: true, cancelled: false, alreadyFinished: true, stopped: true, message: 'Operation finished before cancel took effect.' }
      }
      if (oc?.forcedStop) {
        return { ok: true, cancelled: true, forcedStop: true, leftoverFiles: oc.leftoverFiles ?? [], stopped: !activeTasks.has(taskId), message: oc.error || 'Operation was forced to stop.' }
      }
      return { ok: true, cancelled: true, stopped: !activeTasks.has(taskId) }
    }
    if (flag) return { ok: true, cancelled: true, stopped: true }
    return { ok: true, cancelled: false, stopped: true }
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

  ipcMain.handle('production:handoffList', async (event): Promise<ProductionHandoffView[]> => {
    assertTrusted(event)
    // R5 & R7: Reconcile dead-PID running proposals to 'interrupted'; throw on corrupt queue without overwriting!
    const strict = reconcileInterruptedHandoffs()
    if (!strict.ok) throw new Error(strict.error)
    const items = strict.items
    const roots = readApprovedRoots ? await readApprovedRoots() : []
    const views: ProductionHandoffView[] = []

    for (let idx = 0; idx < items.length; idx++) {
      const item = items[idx]
      // T11: Isolate malformed/null queue entries one at a time without breaking the rest of the list.
      if (!item || typeof item !== 'object' || typeof item.id !== 'string' || typeof item.status !== 'string' || typeof item.operation !== 'string') {
        views.push({
          id: `invalid_entry_${idx}`,
          operation: 'production_optimize',
          sourcePath: '',
          sourceSha256: '',
          outputPath: '',
          destination: '',
          inputHashes: {},
          willChange: [],
          potentialLosses: [],
          params: {},
          reason: '',
          proposedAt: '',
          status: 'failed',
          previewError: 'Invalid queue entry skipped.'
        })
        continue
      }
      if (item.status !== 'pending') {
        views.push({ ...item, expired: item.status === 'expired' })
        continue
      }
      if (isHandoffExpired(item)) {
        views.push({
          ...item,
          expired: true,
          willChange: [],
          potentialLosses: [],
          previewError: 'Proposal expired (older than 7 days).'
        })
        continue
      }
      if (!item.inputHashes || Object.keys(item.inputHashes).length === 0) {
        views.push({
          ...item,
          willChange: [],
          potentialLosses: [],
          previewError: 'Proposal has no bound input hashes and cannot be approved.'
        })
        continue
      }
      try {
        const resumeEnabled = item.operation === 'production_workflow_run' && item.params?.resume === true
        const startOverEnabled = item.operation === 'production_workflow_run' && item.params?.start_over === true
        const { canonicalArgs, inputHashes: freshHashes } = canonicalizeAndHashOperation(item.operation, item.params, {
          resolveRead: (raw) => resolveApprovedReadFile(raw, roots),
          resolveWriteFile: (raw, key) =>
            resolveApprovedOutputPath(raw, roots, 'file', {
              allowExistingRegularFile: key === 'checkpoint_path' && (resumeEnabled || startOverEnabled)
            }),
          resolveWriteDir: (raw) => resolveApprovedOutputPath(raw, roots, 'dir', { allowExistingDirSymlink: true })
        })
        if (!hashesEqual(item.inputHashes, freshHashes)) {
          throw new Error('Input files or hashes changed since the agent proposed this action.')
        }
        // Always compute fresh preview & losses on the desktop — NEVER trust stored JSON text (S7)!
        const enginePrev = await runEngine({
          ...canonicalArgs,
          cmd: 'production_preview',
          operation: item.operation,
          authorized_inputs: freshHashes,
          approved_output_roots: roots
        })
        if (!enginePrev.ok || !enginePrev.result) {
          throw new Error(safeProductionError(enginePrev.error ?? 'Desktop preview failed.'))
        }
        const pData = enginePrev.result as {
          destination: string
          willChange: string[]
          potentialLosses: string[]
          warnings?: string[]
          stepErrors?: string[]
          requiredConfirmations?: string[]
          checkpointPath?: string
        }
        const freshWillChange = pData.willChange ?? []
        const freshLosses = pData.potentialLosses ?? []
        const freshWarnings = pData.warnings ?? []
        const freshStepErrors = pData.stepErrors ?? []
        const freshRequiredConfirmations = pData.requiredConfirmations ?? []
        // R2: Include warnings, stepErrors, and requiredConfirmations in approvalDigest!
        const approvalDigest = canonicalProposalDigest({
          id: item.id,
          operation: item.operation,
          params: item.params,
          inputHashes: item.inputHashes,
          destination: pData.destination,
          willChange: freshWillChange,
          potentialLosses: freshLosses,
          warnings: freshWarnings,
          stepErrors: freshStepErrors,
          requiredConfirmations: freshRequiredConfirmations,
          proposedAt: item.proposedAt,
          reason: item.reason
        })
        shownHandoffs.set(`${event.sender.id}:${item.id}`, {
          approvalDigest,
          canonicalArgs,
          freshInputHashes: freshHashes,
          freshDestination: pData.destination,
          freshWillChange,
          freshLosses,
          freshWarnings,
          freshStepErrors,
          freshRequiredConfirmations,
          proposedAt: item.proposedAt,
          reason: item.reason,
          operation: item.operation,
          resumeEnabled,
          startOverEnabled,
          ...(pData.checkpointPath ? { checkpointPath: pData.checkpointPath } : {})
        })
        views.push({
          ...item,
          destination: pData.destination,
          willChange: freshWillChange,
          potentialLosses: freshLosses,
          warnings: freshWarnings,
          stepErrors: freshStepErrors,
          requiredConfirmations: freshRequiredConfirmations,
          ...(pData.checkpointPath ? { checkpointPath: pData.checkpointPath } : {}),
          approvalDigest,
          expired: false
        })
      } catch (err) {
        shownHandoffs.delete(`${event.sender.id}:${item.id}`)
        views.push({
          ...item,
          willChange: [],
          potentialLosses: [],
          previewError: safeProductionError(err)
        })
      }
    }
    return views
  })

  ipcMain.handle(
    'production:handoffResolve',
    async (
      event,
      id: string,
      decision: 'approved' | 'rejected' | 'dismiss',
      note?: string,
      approvalDigest?: string,
      confirmations?: { confirm_destructive?: boolean }
    ) => {
      assertTrusted(event)

      // R5: Allow dismissing an interrupted proposal; NEVER rerun it!
      if (decision === 'dismiss') {
        return mutateProductionHandoffs<{ ok: boolean; error?: string; item?: ProductionHandoffItem }>((items) => {
          const target = items.find((i) => i && typeof i === 'object' && i.id === id)
          if (!target) return { items, result: { ok: false, error: 'Handoff proposal not found.' }, persist: false }
          if (target.status !== 'interrupted') {
            return { items, result: { ok: false, error: `Only interrupted proposals can be dismissed (status: '${target.status}').` }, persist: false }
          }
          target.status = 'dismissed'
          target.resolvedAt = new Date().toISOString()
          target.resolutionNote = (note || 'Dismissed after interruption; verify output folder before re-running.').slice(0, 300)
          shownHandoffs.delete(`${event.sender.id}:${id}`)
          return { items, result: { ok: true, item: target } }
        })
      }

      if (decision === 'rejected') {
        return mutateProductionHandoffs<{ ok: boolean; error?: string; item?: ProductionHandoffItem }>((items) => {
          const target = items.find((i) => i && typeof i === 'object' && i.id === id)
          if (!target) return { items, result: { ok: false, error: 'Handoff proposal not found.' }, persist: false }
          if (target.status !== 'pending') {
            return { items, result: { ok: false, error: 'Proposal has already been resolved or claimed.' }, persist: false }
          }
          target.status = 'rejected'
          target.resolvedAt = new Date().toISOString()
          if (note) target.resolutionNote = note.slice(0, 300)
          shownHandoffs.delete(`${event.sender.id}:${id}`)
          return { items, result: { ok: true, item: target } }
        })
      }

      // Human approved: require digest shown by desktop!
      const key = `${event.sender.id}:${id}`
      const shown = shownHandoffs.get(key)
      if (!approvalDigest || typeof approvalDigest !== 'string') {
        return { ok: false, error: 'APPROVAL_DIGEST_REQUIRED: Review the fresh desktop preview before approving.' }
      }
      if (!shown || shown.approvalDigest !== approvalDigest) {
        return { ok: false, error: 'PROPOSAL_TAMPERED: Displayed approval digest does not match the desktop preview.' }
      }
      // R2: Require explicit confirmation right on the approval screen if missing!
      if (shown.freshRequiredConfirmations.includes('confirm_destructive') && confirmations?.confirm_destructive !== true) {
        return { ok: false, error: 'CONFIRMATION_REQUIRED: Check the destructive-action confirmation box before approving.' }
      }

      const roots = readApprovedRoots ? await readApprovedRoots() : []
      if (!roots.length) {
        return { ok: false, error: 'No approved agent folders are configured.' }
      }

      // R4: Hash all input files BEFORE acquiring the queue lock so I/O never holds the lock!
      const preStrict = readProductionHandoffsStrict()
      if (!preStrict.ok) return { ok: false, error: preStrict.error }
      const preTarget = preStrict.items.find((i) => i && typeof i === 'object' && i.id === id)
      if (!preTarget) return { ok: false, error: 'Handoff proposal not found.' }
      if (preTarget.status !== 'pending') {
        return { ok: false, error: `ALREADY_CLAIMED: Proposal status is '${preTarget.status}'.` }
      }
      if (isHandoffExpired(preTarget)) {
        return mutateProductionHandoffs<{ ok: boolean; error: string; item?: ProductionHandoffItem }>((items) => {
          const t = items.find((i) => i && typeof i === 'object' && i.id === id)
          if (t && t.status === 'pending') {
            t.status = 'expired'
            t.resolvedAt = new Date().toISOString()
            t.resolutionNote = 'Proposal expired (older than 7 days).'
          }
          return { items, result: { ok: false, error: 'PROPOSAL_EXPIRED: Proposal is older than 7 days.', item: t } }
        })
      }
      if (!preTarget.inputHashes || Object.keys(preTarget.inputHashes).length === 0) {
        return { ok: false, error: 'MISSING_HASH: Proposal has no bound input hashes.' }
      }

      let preCanonicalArgs: Record<string, unknown>
      let preFreshHashes: Record<string, string>
      try {
        const resumeEnabled = preTarget.operation === 'production_workflow_run' && preTarget.params?.resume === true
        const startOverEnabled = preTarget.operation === 'production_workflow_run' && preTarget.params?.start_over === true
        const canon = canonicalizeAndHashOperation(preTarget.operation, preTarget.params, {
          resolveRead: (raw) => resolveApprovedReadFile(raw, roots),
          resolveWriteFile: (raw, k) =>
            resolveApprovedOutputPath(raw, roots, 'file', {
              allowExistingRegularFile: k === 'checkpoint_path' && (resumeEnabled || startOverEnabled)
            }),
          resolveWriteDir: (raw) => resolveApprovedOutputPath(raw, roots, 'dir', { allowExistingDirSymlink: true })
        })
        preCanonicalArgs = canon.canonicalArgs
        preFreshHashes = canon.inputHashes
      } catch (err) {
        return { ok: false, error: safeProductionError(err) }
      }
      if (!hashesEqual(preTarget.inputHashes, preFreshHashes)) {
        return { ok: false, error: 'SOURCE_CHANGED: Input files changed since proposal.' }
      }
      // T1: Refuse if ANY freshly resolved input or output path differs from what was shown in preview!
      const freshOutPath =
        typeof preCanonicalArgs.output === 'string'
          ? preCanonicalArgs.output
          : (typeof preCanonicalArgs.output_dir === 'string' ? preCanonicalArgs.output_dir : '')
      if (
        stableArgsJson(preCanonicalArgs) !== stableArgsJson(shown.canonicalArgs) ||
        (freshOutPath && freshOutPath !== shown.freshDestination)
      ) {
        return { ok: false, error: 'PROPOSAL_PATH_CHANGED: Resolved input or output path changed since preview.' }
      }
      if (shown.freshRequiredConfirmations.includes('confirm_destructive') && confirmations?.confirm_destructive === true) {
        preCanonicalArgs = { ...preCanonicalArgs, confirm_destructive: true }
      }

      // Atomically lock, reread, verify digest + expiry, and CLAIM ('running' + claimedByPid) — NO file hashing inside lock!
      type ClaimResult =
        | { ok: true; canonicalArgs: Record<string, unknown>; inputHashes: Record<string, string>; operation: ProductionWriteOp }
        | { ok: false; error: string; item?: ProductionHandoffItem }
      const claimed: ClaimResult = mutateProductionHandoffs<ClaimResult>((items) => {
        const target = items.find((i) => i && typeof i === 'object' && i.id === id)
        if (!target) return { items, result: { ok: false as const, error: 'Handoff proposal not found.' }, persist: false }
        if (target.status !== 'pending') {
          return { items, result: { ok: false as const, error: `ALREADY_CLAIMED: Proposal status is '${target.status}'.` }, persist: false }
        }
        if (isHandoffExpired(target)) {
          target.status = 'expired'
          target.resolvedAt = new Date().toISOString()
          target.resolutionNote = 'Proposal expired (older than 7 days).'
          return { items, result: { ok: false as const, error: 'PROPOSAL_EXPIRED: Proposal is older than 7 days.', item: target } }
        }
        if (!hashesEqual(target.inputHashes, preFreshHashes)) {
          return { items, result: { ok: false as const, error: 'SOURCE_CHANGED: Proposal inputs changed while waiting to claim.' }, persist: false }
        }
        const diskDigest = canonicalProposalDigest({
          id: target.id,
          operation: target.operation,
          params: target.params,
          inputHashes: target.inputHashes,
          destination: shown.freshDestination,
          willChange: shown.freshWillChange,
          potentialLosses: shown.freshLosses,
          warnings: shown.freshWarnings,
          stepErrors: shown.freshStepErrors,
          requiredConfirmations: shown.freshRequiredConfirmations,
          proposedAt: target.proposedAt,
          reason: target.reason
        })
        if (diskDigest !== approvalDigest) {
          return { items, result: { ok: false as const, error: 'PROPOSAL_TAMPERED: Stored proposal changed after preview.' }, persist: false }
        }
        target.status = 'running'
        target.claimedAt = new Date().toISOString()
        target.claimedByPid = process.pid
        const pStart = getPidStartTime(process.pid)
        if (pStart) target.claimedByPidStartTime = pStart
        if (note) target.resolutionNote = note.slice(0, 300)
        return {
          items,
          result: { ok: true as const, canonicalArgs: preCanonicalArgs, inputHashes: preFreshHashes, operation: target.operation }
        }
      })

      if (!claimed.ok) return claimed
      shownHandoffs.delete(key)

      // Execute OUTSIDE the lock; then lock + reread again to persist final status without losing new proposals!
      let execRes: { ok: boolean; code?: string; error?: string; result?: unknown }
      try {
        execRes = await runEngine(
          {
            ...claimed.canonicalArgs,
            cmd: claimed.operation,
            authorized_inputs: claimed.inputHashes,
            approved_output_roots: roots
          },
          shown.checkpointPath ? { checkpointPath: shown.checkpointPath } : undefined
        )
      } catch (err) {
        execRes = { ok: false, error: safeProductionError(err) }
      }

      type FinalHandoffResult = { ok: boolean; error?: string; item?: ProductionHandoffItem; result?: unknown }
      // T9: Retry final status persistence on transient lock timeouts so completed runs are not stranded in 'running'.
      let lastLockErr: unknown
      for (let attempt = 0; attempt < 3; attempt++) {
        try {
          return mutateProductionHandoffs<FinalHandoffResult>((items) => {
            const target = items.find((i) => i && typeof i === 'object' && i.id === id)
            if (!target) {
              return {
                items,
                result: execRes.ok
                  ? { ok: true, result: execRes.result }
                  : { ok: false, error: safeProductionError(execRes.error) },
                persist: false
              }
            }
            target.resolvedAt = new Date().toISOString()
            if (!execRes.ok) {
              target.status = 'failed'
              target.resolutionNote = safeProductionError(execRes.error)
              return { items, result: { ok: false, error: target.resolutionNote, item: target } }
            }
            const outObj = (execRes.result ?? {}) as Record<string, unknown>
            // R2: NEVER record a workflow where every file failed as 'executed'!
            if (outObj.runStatus === 'failed') {
              const failedList = Array.isArray(outObj.failedFiles) ? outObj.failedFiles.join(', ') : ''
              target.status = 'failed'
              target.executionResult = outObj
              target.resolutionNote = `failed${failedList ? `: ${failedList}` : ''}`
              return { items, result: { ok: false, error: target.resolutionNote, item: target, result: execRes.result } }
            }
            if (outObj.runStatus === 'partly done') {
              const failedList = Array.isArray(outObj.failedFiles) ? outObj.failedFiles.join(', ') : ''
              target.status = 'partly_done'
              target.executionResult = outObj
              target.resolutionNote = `partly done${failedList ? ` (failed: ${failedList})` : ''}`
              return { items, result: { ok: true, item: target, result: execRes.result } }
            }
            target.status = 'executed'
            target.executionResult = outObj
            return { items, result: { ok: true, item: target, result: execRes.result } }
          })
        } catch (err) {
          lastLockErr = err
          const msg = err instanceof Error ? err.message : String(err)
          if (!msg.includes('HANDOFF_LOCK_TIMEOUT') || attempt === 2) throw err
        }
      }
      throw lastLockErr
    }
  )
}
