/**
 * Milestones 28, 50, 51 & 67 (DI-001, DI-002, DI-018):
 * Production Electron Main-Process IPC Module for Document Intelligence.
 *
 * Security & authorization invariants:
 * - Every IPC handler verifies `assertTrusted(event)` (`assertTrustedIpc`).
 * - Selecting a single file via `documentIntelligence:chooseFile` authorizes ONLY
 *   that exact canonical file (`selectedFiles` with `(dev, ino)` identity check).
 *   It NEVER expands authorization to the parent folder or sibling documents (fixes DI-018).
 * - Choosing an export destination via `documentIntelligence:chooseSave` authorizes
 *   ONLY that exact canonical destination (`selectedOutputs`) and refuses to target
 *   any open input document in place.
 * - A batch run writes only to one new folder the person picked a place for
 *   (`documentIntelligence:chooseOutputFolder`), and each pick is good for one run.
 * - Engine state (preview tokens, batch checkpoints) goes in the app's own data
 *   folder, never in an approved folder or a shared temp folder.
 * - Approved folders come strictly from LedgerPDF's `readApprovedRoots` (`readAgentRoots`).
 * - Supports background hidden-dev test automation (`hiddenDevTest`) via env overrides
 *   matching LedgerPDF's existing IPC modules (`compare-pages.ts`, `edit-copy.ts`).
 */

import { existsSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import {
  BrowserWindow,
  ipcMain,
  shell,
  type Dialog,
  type IpcMainInvokeEvent,
  type OpenDialogOptions,
  type SaveDialogOptions,
  type WebContents
} from 'electron'
import {
  DOCUMENT_INTELLIGENCE_MCP_TOOLS,
  DESKTOP_TOOL_INPUT_SCHEMAS,
  type DocumentIntelligenceToolName
} from '../shared/document-intelligence/mcp-contracts'
import {
  isApplicationPrivateOriginal,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

export interface DocIntelMainDependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  readApprovedRoots: () => Promise<string[]>
  /** Matches the main process `defaultSaveDir`, which resolves undefined when no folder applies. */
  defaultDir?: () => Promise<string | undefined>
  /** The app's own data folder for Document Intelligence state. */
  stateDir: () => string
  hiddenDevTest?: boolean
  revealPath?: (target: string) => void
  /** Person-opened binder original grant check (no agent roots or agent-pushed sources). */
  authorizeOriginal?: (path: string) => string
  /** Every file opened in this session, for refusing to save over one. */
  openedFiles?: () => Iterable<string>
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
}

interface FileIdentity {
  canonical: string
  dev: bigint
  ino: bigint
  openOriginal?: VerifiedOpenDocument
}

interface WindowGrants {
  /** Exact canonical files selected by the user via native open dialog (NO folder expansion). */
  selectedFiles: Map<string, FileIdentity>
  /** Exact canonical destinations selected by the user via native save dialog. */
  selectedOutputs: Set<string>
  /** New folders picked for a batch run. `true` until that one run starts. */
  batchFolders: Map<string, boolean>
}

export function registerDocumentIntelligenceIpc({
  assertTrusted,
  runEngine,
  dialog,
  readApprovedRoots,
  defaultDir,
  stateDir,
  hiddenDevTest = false,
  revealPath = (target: string) => { shell.showItemInFolder(target) },
  authorizeOriginal,
  openedFiles,
  isActiveWorkingCopy
}: DocIntelMainDependencies): void {
  const grantsByWindow = new WeakMap<WebContents, WindowGrants>()
  const choices = new WeakMap<WebContents, number>()

  function getGrants(sender: WebContents): WindowGrants {
    let g = grantsByWindow.get(sender)
    if (!g) {
      g = { selectedFiles: new Map(), selectedOutputs: new Set(), batchFolders: new Map() }
      grantsByWindow.set(sender, g)
    }
    return g
  }

  /** Re-verify `(dev, ino)` identity (and open-original digest/grant) of granted single files before each engine invocation. */
  async function verifiedSelectedFiles(sender: WebContents): Promise<string[]> {
    const g = getGrants(sender)
    const valid: string[] = []
    for (const [key, ident] of g.selectedFiles.entries()) {
      try {
        if (ident.openOriginal) {
          await reverifyOpenDocumentOriginal(ident.openOriginal, { authorizeOriginal, isActiveWorkingCopy })
          valid.push(ident.canonical)
          continue
        }
        const liveCanon = await realpath(ident.canonical)
        const liveStat = await stat(liveCanon, { bigint: true })
        if (
          liveCanon === ident.canonical &&
          liveStat.isFile() &&
          liveStat.dev === ident.dev &&
          liveStat.ino === ident.ino &&
          !isApplicationPrivateOriginal(ident.canonical, liveCanon, isActiveWorkingCopy)
        ) {
          valid.push(ident.canonical)
        } else {
          g.selectedFiles.delete(key)
        }
      } catch {
        // Keep the pinned original so a later request cannot fall back to an approved folder.
        if (!ident.openOriginal && g.selectedFiles.get(key) === ident) g.selectedFiles.delete(key)
      }
    }
    return valid
  }

  async function canonicalizeTarget(rawTarget: string): Promise<string> {
    const resolved = path.resolve(rawTarget)
    const parentCanon = await realpath(path.dirname(resolved))
    return path.join(parentCanon, path.basename(resolved))
  }

  ipcMain.handle('documentIntelligence:listTools', async (event) => {
    assertTrusted(event)
    return { ok: true, tools: [...DOCUMENT_INTELLIGENCE_MCP_TOOLS] }
  })

  ipcMain.handle('documentIntelligence:chooseFile', async (event) => {
    assertTrusted(event)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    let chosenRaw: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_DOCINTEL_FILE) {
      chosenRaw = process.env.WPT_DEV_DOCINTEL_FILE
    } else {
      const startDir: string | undefined = defaultDir ? await defaultDir() : undefined
      const options: OpenDialogOptions = {
        title: 'Choose a PDF or Office document for Document Intelligence',
        ...(startDir ? { defaultPath: startDir } : {}),
        properties: ['openFile'],
        filters: [
          {
            name: 'Supported Documents',
            extensions: ['pdf', 'docx', 'xlsx', 'pptx', 'csv', 'md', 'html', 'txt', 'png', 'jpg', 'jpeg', 'tif', 'tiff', 'webp']
          }
        ]
      }
      const parent = BrowserWindow.fromWebContents(event.sender)
      const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
      if (picked.canceled || !picked.filePaths[0]) return null
      chosenRaw = picked.filePaths[0]
    }
    const chosen = path.resolve(chosenRaw)
    const canonical = await realpath(chosen)
    const info = await stat(canonical, { bigint: true })
    if (!info.isFile()) throw new Error('Choose a readable regular file.')
    if (isApplicationPrivateOriginal(chosen, canonical, isActiveWorkingCopy)) {
      throw new Error('Choose an ordinary saved document, not a binder working copy or temporary draft.')
    }
    assertTrusted(event)
    if (choices.get(event.sender) !== choice) {
      throw new Error('The document selection changed. Choose it again.')
    }
    const g = getGrants(event.sender)
    // DI-018 FIX: Authorize ONLY the exact chosen file — NEVER add path.dirname(canonical)!
    g.selectedFiles.set(canonical, { canonical, dev: info.dev, ino: info.ino })
    return { path: canonical, name: path.basename(canonical) }
  })

  ipcMain.handle(
    'documentIntelligence:openOriginal',
    async (event, raw: unknown): Promise<{ path: string; name: string; pageIndex: number }> => {
      assertTrusted(event)
      const choice = (choices.get(event.sender) ?? 0) + 1
      choices.set(event.sender, choice)
      const verified = await verifyOpenDocumentOriginal(raw, { authorizeOriginal, isActiveWorkingCopy })
      await reverifyOpenDocumentOriginal(verified, { authorizeOriginal, isActiveWorkingCopy })
      assertTrusted(event)
      if (choices.get(event.sender) !== choice) {
        throw new Error('The document selection changed. Choose it again.')
      }
      const g = getGrants(event.sender)
      // Read-only grant for this single file only — never grants its parent folder or any output path.
      g.selectedFiles.set(verified.canonical, {
        canonical: verified.canonical,
        dev: verified.dev,
        ino: verified.ino,
        openOriginal: verified
      })
      return {
        path: verified.canonical,
        name: path.basename(verified.chosen),
        pageIndex: verified.sourceIndex
      }
    }
  )

  ipcMain.handle('documentIntelligence:chooseSave', async (event, payload: unknown) => {
    assertTrusted(event)
    const req = (payload ?? {}) as { suggestedName?: unknown; format?: unknown; sourcePath?: unknown }
    const fmt = typeof req.format === 'string' && /^[a-z0-9]{1,8}$/i.test(req.format) ? req.format.toLowerCase() : 'xlsx'
    const baseSuggested =
      typeof req.suggestedName === 'string' && req.suggestedName.trim()
        ? path.basename(req.suggestedName.trim())
        : `document-intelligence-export.${fmt}`

    let targetRaw: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_DOCINTEL_SAVE) {
      targetRaw = process.env.WPT_DEV_DOCINTEL_SAVE
    } else {
      const baseDir: string | undefined =
        typeof req.sourcePath === 'string' && req.sourcePath.trim()
          ? path.dirname(path.resolve(req.sourcePath))
          : (defaultDir ? await defaultDir() : undefined)
      const options: SaveDialogOptions = {
        title: `Save Document Intelligence export (${fmt.toUpperCase()})`,
        defaultPath: baseDir ? path.join(baseDir, baseSuggested) : baseSuggested,
        filters: [{ name: `${fmt.toUpperCase()} Export`, extensions: [fmt] }]
      }
      const parent = BrowserWindow.fromWebContents(event.sender)
      const picked = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
      if (picked.canceled || !picked.filePath) return null
      targetRaw = picked.filePath
    }

    const canonicalTarget = await canonicalizeTarget(targetRaw)
    if (isApplicationPrivateOriginal(canonicalTarget, canonicalTarget, isActiveWorkingCopy)) {
      throw new Error('Choose an ordinary destination outside LedgerPDF’s private working files.')
    }
    const g = getGrants(event.sender)
    if (g.selectedFiles.has(canonicalTarget)) {
      throw new Error('Choose a new destination file; original source documents cannot be overwritten in place.')
    }
    // The same file under another spelling, such as other capitals on a Mac disk.
    const existing = await stat(canonicalTarget, { bigint: true }).catch(() => null)
    if (existing) {
      for (const file of g.selectedFiles.values()) {
        if (file.dev === existing.dev && file.ino === existing.ino) {
          throw new Error('Choose a new destination file; original source documents cannot be overwritten in place.')
        }
      }
      if (fmt !== 'pdf' && path.extname(canonicalTarget).toLowerCase() === '.pdf') {
        throw new Error('Choose a new file name. An existing PDF is never replaced with another kind of file.')
      }
      for (const file of openedFiles?.() ?? []) {
        const open = await stat(file, { bigint: true }).catch(() => null)
        if (open && open.dev === existing.dev && open.ino === existing.ino) {
          throw new Error('Choose a new file name. That file is open in LedgerPDF.')
        }
      }
    }
    g.selectedOutputs.add(canonicalTarget)
    return {
      path: canonicalTarget,
      name: path.basename(canonicalTarget),
      exists: existsSync(canonicalTarget)
    }
  })

  ipcMain.handle('documentIntelligence:chooseOutputFolder', async (event) => {
    assertTrusted(event)
    let chosenRaw: string
    if (hiddenDevTest && process.env.WPT_DEV_DOCINTEL_FOLDER) {
      chosenRaw = process.env.WPT_DEV_DOCINTEL_FOLDER
    } else {
      const startDir: string | undefined = defaultDir ? await defaultDir() : undefined
      const options: OpenDialogOptions = {
        title: 'Choose where to save the batch files',
        buttonLabel: 'Save Here',
        ...(startDir ? { defaultPath: startDir } : {}),
        properties: ['openDirectory', 'createDirectory']
      }
      const parent = BrowserWindow.fromWebContents(event.sender)
      const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
      if (picked.canceled || !picked.filePaths[0]) return null
      chosenRaw = picked.filePaths[0]
    }
    const chosen = await realpath(path.resolve(chosenRaw))
    if (!(await stat(chosen)).isDirectory()) throw new Error('Choose a folder for the batch files.')
    assertTrusted(event)
    // Grant one new folder, never the chosen folder itself, so a run cannot replace anything already there.
    const now = new Date()
    const two = (n: number): string => String(n).padStart(2, '0')
    const stamp = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())} ${two(now.getHours())}${two(now.getMinutes())}${two(now.getSeconds())}`
    const { batchFolders } = getGrants(event.sender)
    let target = path.join(chosen, `LedgerPDF batch ${stamp}`)
    for (let n = 2; existsSync(target) || batchFolders.has(target); n++) {
      target = path.join(chosen, `LedgerPDF batch ${stamp} (${n})`)
    }
    batchFolders.set(target, true)
    return { path: target, name: path.basename(target) }
  })

  ipcMain.handle('documentIntelligence:revealFile', async (event, payload: unknown) => {
    assertTrusted(event)
    const raw = typeof payload === 'string' ? payload : (payload as { path?: unknown } | null)?.path
    if (typeof raw !== 'string' || !raw.trim()) return { ok: false }
    const canonical = await realpath(path.resolve(raw))
    const g = getGrants(event.sender)
    const roots = await readApprovedRoots()
    const validFiles = await verifiedSelectedFiles(event.sender)
    const inOutput = g.selectedOutputs.has(canonical) || validFiles.includes(canonical) || g.batchFolders.has(canonical)
    const inRoot = roots.some((r) => {
      try {
        const rel = path.relative(path.resolve(r), canonical)
        return rel !== '' && !rel.startsWith('..') && !path.isAbsolute(rel)
      } catch {
        return false
      }
    })
    if (!inOutput && !inRoot) {
      return { ok: false, error: 'PATH_OUTSIDE_APPROVED_ROOTS' }
    }
    revealPath(canonical)
    return { ok: true, path: canonical }
  })

  ipcMain.handle('documentIntelligence:invoke', async (event, payload: unknown) => {
    assertTrusted(event)
    if (!payload || typeof payload !== 'object') {
      return { ok: false, error: { code: 'INVALID_REQUEST', message: 'Expected { tool, args }.' } }
    }
    const { tool, args } = payload as { tool?: unknown; args?: unknown }
    if (typeof tool !== 'string' || !(DOCUMENT_INTELLIGENCE_MCP_TOOLS as readonly string[]).includes(tool)) {
      return { ok: false, error: { code: 'UNKNOWN_TOOL', message: `Unknown Document Intelligence tool '${String(tool)}'.` } }
    }
    const toolName = tool as DocumentIntelligenceToolName
    const parsed = DESKTOP_TOOL_INPUT_SCHEMAS[toolName].safeParse(args ?? {})
    if (!parsed.success) {
      if (parsed.error.issues.some((i) => i.path[0] === 'corrected_table')) {
        return {
          ok: false,
          error: { code: 'CORRECTED_TABLE_INVALID', message: 'The corrected table is uneven or too large to export.' }
        }
      }
      return {
        ok: false,
        error: {
          code: 'INVALID_ARGUMENTS',
          message: parsed.error.issues.map((i) => `${i.path.join('.')}: ${i.message}`).join('; ')
        }
      }
    }
    const grants = getGrants(event.sender)
    const input = 'path' in parsed.data && typeof parsed.data.path === 'string' ? path.resolve(parsed.data.path) : null
    const original = input ? grants.selectedFiles.get(input)?.openOriginal : undefined
    const approvedRoots = await readApprovedRoots()
    const approvedFiles = await verifiedSelectedFiles(event.sender)
    if (original && !approvedFiles.includes(original.canonical)) {
      return {
        ok: false,
        error: { code: 'STALE_OPEN_ORIGINAL', message: 'The original PDF changed or moved. Choose the PDF again.' }
      }
    }
    const approvedOutputs = Array.from(grants.selectedOutputs)
    if (approvedRoots.length === 0 && approvedFiles.length === 0) {
      return {
        ok: false,
        error: {
          code: 'NO_APPROVED_ROOTS',
          message: 'Approve a folder in Agent Access or choose a document first.'
        }
      }
    }
    const approvedOutputFolders: string[] = []
    if (toolName === 'document_batch_submit') {
      const { batchFolders } = getGrants(event.sender)
      const outputDir = String(parsed.data.output_dir)
      if (batchFolders.get(outputDir) !== true) {
        return {
          ok: false,
          error: { code: 'OUTPUT_FOLDER_REQUIRED', message: 'Choose a folder for the batch files first.' }
        }
      }
      batchFolders.set(outputDir, false)
      approvedOutputFolders.push(outputDir)
    }
    const response = await runEngine({
      cmd: 'docintel_invoke',
      tool: toolName,
      args: original ? { ...parsed.data, expected_sha256: original.sha256 } : parsed.data,
      approved_roots: approvedRoots,
      approved_files: approvedFiles,
      approved_outputs: approvedOutputs,
      approved_output_folders: approvedOutputFolders,
      state_dir: stateDir()
    })
    return response.result ?? response
  })

  ipcMain.handle('documentIntelligence:renderPage', async (event, payload: unknown) => {
    assertTrusted(event)
    const { path: filePath, pageIndex, expectedSha256 } = (payload ?? {}) as {
      path?: unknown; pageIndex?: unknown; expectedSha256?: unknown
    }
    if (expectedSha256 !== undefined && (typeof expectedSha256 !== 'string' || !/^[a-f0-9]{64}$/.test(expectedSha256))) {
      return { ok: false, error: { code: 'INVALID_REQUEST', message: 'Invalid OCR source digest.' } }
    }
    if (typeof filePath !== 'string' || !filePath.trim()) {
      return { ok: false, error: { code: 'INVALID_PATH', message: 'Provide a PDF path.' } }
    }
    const approvedRoots = await readApprovedRoots()
    const approvedFiles = await verifiedSelectedFiles(event.sender)
    const approvedOutputs = Array.from(getGrants(event.sender).selectedOutputs)
    const response = await runEngine({
      cmd: 'docintel_render_page',
      ...(expectedSha256 !== undefined ? { expected_sha256: expectedSha256 } : {}),
      path: filePath,
      page_index: typeof pageIndex === 'number' && Number.isInteger(pageIndex) && pageIndex >= 0 ? pageIndex : 0,
      approved_roots: approvedRoots,
      approved_files: approvedFiles,
      approved_outputs: approvedOutputs,
      state_dir: stateDir()
    })
    return response.result ?? response
  })
}
