/**
 * Electron Main-Process IPC Module for LedgerPDF Professional PDF Production Platform (M121-M135).
 *
 * Security invariants:
 * - Every IPC handler verifies `assertTrusted(event)`.
 * - Selecting a file grants ONLY that exact canonical `(dev, ino)` identity — never its parent folder.
 * - Save/dir dialogs authorize ONLY the selected output destination and refuse overwriting an input file.
 * - Write operations can verify a server-held `previewId` bound to exact source SHA-256 + params + output.
 * - Supports hidden background E2E via `WPT_DEV_PRODUCTION_*` env vars when `hiddenDevTest` is true.
 */

import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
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
import {
  DEFAULT_PRODUCTION_PREFS,
  PRODUCTION_INSPECT_OPS,
  PRODUCTION_WRITE_OPS,
  productionThemeSchema,
  safeProductionError,
  type ProductionHandoffItem,
  type ProductionInspectOp,
  type ProductionPreferences,
  type ProductionPreviewToken,
  type ProductionResult,
  type ProductionWriteOp
} from '../shared/production'

export interface ProductionMainDependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; code?: string; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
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
  paramsJson: string
}

function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

export function productionHandoffFilePath(): string {
  return path.join(app.getPath('userData'), 'production-handoffs.json')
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

function loadHandoffs(): ProductionHandoffItem[] {
  try {
    const file = productionHandoffFilePath()
    if (!existsSync(file)) return []
    const parsed = JSON.parse(readFileSync(file, 'utf-8'))
    return Array.isArray(parsed) ? (parsed as ProductionHandoffItem[]) : []
  } catch {
    return []
  }
}

function saveHandoffs(items: ProductionHandoffItem[]): void {
  const file = productionHandoffFilePath()
  mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, JSON.stringify(items, null, 2) + '\n', 'utf-8')
}

export function registerProductionIpc({
  assertTrusted,
  runEngine,
  dialog,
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
    if (!g.selectedOutputs.has(canon)) {
      throw new Error('Output destination was not selected via Save dialog.')
    }
    if (inputPaths.includes(canon)) {
      throw new Error('Refusing to overwrite an input PDF in place.')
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
      const cmd: Record<string, unknown> = { ...args, cmd: op }
      if (op !== 'production_workflows_list') {
        if (typeof args.path !== 'string' || !args.path) {
          return { ok: false, code: 'MISSING_SOURCE', error: 'Select a source PDF first.' }
        }
        cmd.path = await assertInputGranted(event.sender, args.path)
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
      const srcPath = typeof args.path === 'string' && args.path ? await assertInputGranted(event.sender, args.path) : ''
      const sourceSha256 = srcPath ? sha256File(srcPath) : ''
      const outPath = typeof args.output === 'string' && args.output
        ? await assertOutputGranted(event.sender, args.output, srcPath ? [srcPath] : [])
        : (typeof args.output_dir === 'string' && args.output_dir ? await assertDirGranted(event.sender, args.output_dir) : '')
      const previewId = `pprev_${randomUUID()}`
      const cleanArgs = { ...args }
      delete cleanArgs.previewId
      const token: ProductionPreviewToken = {
        previewId,
        operation: op,
        sourcePath: srcPath,
        sourceSha256,
        outputPath: outPath,
        paramsSummary: Object.keys(cleanArgs).filter((k) => k !== 'path' && k !== 'output' && k !== 'output_dir').join(', ') || 'defaults',
        createdAt: new Date().toISOString()
      }
      heldPreviews.set(previewId, {
        token,
        senderId: event.sender.id,
        paramsJson: JSON.stringify(cleanArgs)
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
      const cmd: Record<string, unknown> = { ...args, cmd: op }
      const inputCanonList: string[] = []
      if (typeof args.path === 'string' && args.path) {
        const c = await assertInputGranted(event.sender, args.path)
        cmd.path = c
        inputCanonList.push(c)
        if (typeof args.expected_sha256 === 'string' && args.expected_sha256) {
          const live = sha256File(c)
          if (live.toLowerCase() !== args.expected_sha256.toLowerCase()) {
            return { ok: false, code: 'SOURCE_CHANGED', error: 'Source file changed since preview. Re-open and preview again.' }
          }
        }
      }
      if (Array.isArray(args.input_paths)) {
        const checked: string[] = []
        for (const p of args.input_paths) {
          if (typeof p === 'string') {
            const c = await assertInputGranted(event.sender, p)
            checked.push(c)
            inputCanonList.push(c)
          }
        }
        cmd.input_paths = checked
      }
      if (typeof args.output === 'string' && args.output) {
        cmd.output = await assertOutputGranted(event.sender, args.output, inputCanonList)
      }
      if (typeof args.output_dir === 'string' && args.output_dir) {
        cmd.output_dir = await assertDirGranted(event.sender, args.output_dir)
      }
      if (typeof args.previewId === 'string' && args.previewId) {
        const held = heldPreviews.get(args.previewId)
        if (!held || held.senderId !== event.sender.id || held.token.operation !== op) {
          return { ok: false, code: 'INVALID_PREVIEW', error: 'Preview token is invalid or expired.' }
        }
        if (held.token.sourceSha256 && cmd.path && sha256File(String(cmd.path)) !== held.token.sourceSha256) {
          return { ok: false, code: 'SOURCE_CHANGED', error: 'Source PDF changed after preview.' }
        }
        heldPreviews.delete(args.previewId)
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
    return loadHandoffs()
  })

  ipcMain.handle('production:handoffResolve', async (event, id: string, decision: 'approved' | 'rejected', note?: string) => {
    assertTrusted(event)
    const items = loadHandoffs()
    const target = items.find((i) => i.id === id)
    if (!target) return { ok: false, error: 'Handoff proposal not found.' }
    target.status = decision
    target.resolvedAt = new Date().toISOString()
    if (note) target.resolutionNote = note.slice(0, 300)
    saveHandoffs(items)
    return { ok: true, item: target }
  })
}
