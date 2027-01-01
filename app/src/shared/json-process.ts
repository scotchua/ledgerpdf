import { spawn } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import { documentPropertiesErrorCode } from './document-properties'

export function restrictedProcessEnv(extra: NodeJS.ProcessEnv = {}): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {}
  for (const key of [
    'PATH',
    'SYSTEMROOT',
    'WINDIR',
    'TEMP',
    'TMP',
    'TMPDIR',
    'LANG',
    'LC_ALL',
    // OCR configuration the engine reads and its own error text tells the
    // user to set; the allowlist silently dropped all three.
    'WPT_TESSERACT',
    'WPT_OCR_ENGINE',
    'TESSDATA_PREFIX'
  ]) {
    if (process.env[key] !== undefined) env[key] = process.env[key]
  }
  return { ...env, ...extra }
}

/**
 * Run one JSON-over-stdio sidecar command with bounded time and protocol output.
 * The PDF parser handles untrusted client files outside the renderer sandbox;
 * it must not inherit API keys or be allowed to hang/grow output forever.
 */
export function runJsonCommand<T extends { ok: boolean; error?: string }>(options: {
  executable: string
  args: string[]
  cwd: string
  env: NodeJS.ProcessEnv
  command: unknown
  timeoutMs?: number
  maxOutputBytes?: number
  signal?: AbortSignal
  checkpointPath?: string
  outputPaths?: string[]
}): Promise<T> {
  const name = typeof options.command === 'object' && options.command !== null && 'cmd' in options.command
    ? options.command.cmd : undefined
  const inspection = name === 'inspect_pdf_accessibility'
  const properties = name === 'document_properties_info' || name === 'document_properties_preview' || name === 'document_properties_apply'
  const productionBatch =
    name === 'production_workflow_run' ||
    name === 'production_bates_batch' ||
    name === 'production_assemble' ||
    name === 'production_cleanup_ocr' ||
    name === 'production_pdfa_convert' ||
    name === 'production_optimize'
  // Every page of a redacted copy is read, so a long file takes as long as OCR does.
  const readsEveryPage = name === 'redact_sensitive_text_apply'
  const envProdTimeout = Number(process.env.WPT_PRODUCTION_TIMEOUT_MS || '')
  const prodTimeoutMs = Number.isFinite(envProdTimeout) && envProdTimeout > 0 ? envProdTimeout : 30 * 60_000
  const privateDiagnostics = inspection || properties
  const timeoutMs = options.timeoutMs ?? (inspection ? 30_000 : properties ? 60_000 : productionBatch ? prodTimeoutMs : readsEveryPage ? 30 * 60_000 : 5 * 60_000)
  const maxOutputBytes = options.maxOutputBytes ?? (privateDiagnostics ? 64 * 1024 : 16 * 1024 * 1024)

  return new Promise((resolve) => {
    const child = spawn(options.executable, options.args, {
      cwd: options.cwd,
      env: options.env,
      stdio: ['pipe', 'pipe', 'pipe']
    })
    let out = ''
    let err = ''
    let outputBytes = 0
    let settled = false
    let stopping = false
    let killEscalation: NodeJS.Timeout | undefined

    const finish = (value: T): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      if (killEscalation) clearTimeout(killEscalation)
      options.signal?.removeEventListener('abort', onAbort)
      resolve(value)
    }
    const fail = (error: string): void => {
      const safeError = inspection ? 'ACCESSIBILITY_OPERATION_REFUSED' : properties ? documentPropertiesErrorCode(error) : error
      finish({ ok: false, error: safeError } as T)
    }
    const leftoverOutputFiles = (): string[] => {
      if (!options.outputPaths?.length) return []
      const found: string[] = []
      for (const p of options.outputPaths) {
        try {
          if (p && existsSync(p)) found.push(p)
        } catch { /* ignore */ }
      }
      return found
    }
    const readCompletedCheckpointCount = (): number | null => {
      const ckpt =
        options.checkpointPath ||
        (typeof options.command === 'object' && options.command !== null && 'checkpoint_path' in options.command
          ? String((options.command as Record<string, unknown>).checkpoint_path ?? '')
          : '')
      if (!ckpt) return null
      try {
        if (!existsSync(ckpt) || statSync(ckpt).size === 0) return 0
        const parsed = JSON.parse(readFileSync(ckpt, 'utf-8')) as { completed?: Record<string, unknown> }
        if (parsed && typeof parsed.completed === 'object' && parsed.completed !== null) {
          return Object.keys(parsed.completed).length
        }
        return 0
      } catch {
        return null
      }
    }
    const parseFinalOutputIfReady = (): (T & { warnings?: string; result?: unknown }) | null => {
      const trimmed = out.trim()
      if (!trimmed) return null
      try {
        const parsed = JSON.parse(trimmed) as T & { warnings?: string; result?: unknown }
        if (parsed && typeof parsed === 'object' && 'ok' in parsed) return parsed
      } catch { /* incomplete */ }
      return null
    }
    // W3/W6/Y1/Y5/Y9: Ask engine to stop with SIGTERM first, give Python 2.5s to roll back unfinished files, only then SIGKILL.
    const stopGracefully = (reasonMsg: string, isCancel: boolean, isTimeout = false): void => {
      if (settled) return
      if (stopping) return
      stopping = true
      clearTimeout(timer)
      let forcedStop = process.platform === 'win32'
      const finishStop = (): void => {
        if (isTimeout) {
          let msg = reasonMsg
          if (name === 'production_workflow_run') {
            const count = readCompletedCheckpointCount()
            msg = count !== null && count > 0
              ? `${reasonMsg}. Progress for ${count} completed file(s) was saved to the checkpoint; choose Resume to continue.`
              : `${reasonMsg}. No completed checkpoint progress was saved before timeout.`
          }
          fail(msg)
          return
        }
        if (isCancel) {
          const finalParsed = parseFinalOutputIfReady()
          if (finalParsed && finalParsed.ok === true && !forcedStop) {
            finish({ ...finalParsed, alreadyFinished: true, warning: 'Operation finished before cancel took effect.' } as unknown as T)
            return
          }
          const leftovers = leftoverOutputFiles()
          if (forcedStop) {
            const tail = leftovers.length ? ` Files left on disk: ${leftovers.join(', ')}.` : ''
            finish({
              ok: false,
              error: `Operation was forced to stop.${tail}`,
              cancelled: true,
              forcedStop: true,
              ...(leftovers.length ? { leftoverFiles: leftovers } : {})
            } as unknown as T)
            return
          }
          finish({ ok: false, error: reasonMsg, cancelled: true } as unknown as T)
          return
        }
        fail(reasonMsg)
      }
      try { child.kill(inspection ? 'SIGKILL' : 'SIGTERM') } catch { /* already exited */ }
      killEscalation = setTimeout(() => {
        forcedStop = true
        try { child.kill('SIGKILL') } catch { /* already exited */ }
        finishStop()
      }, inspection ? 200 : 2500)
      child.once('close', () => {
        finishStop()
      })
    }
    const onAbort = (): void => {
      stopGracefully('Operation cancelled by user; stopped cleanly.', true)
    }
    if (options.signal) {
      if (options.signal.aborted) {
        child.kill('SIGTERM')
        finish({ ok: false, error: 'Operation cancelled before start.', cancelled: true } as unknown as T)
        return
      }
      options.signal.addEventListener('abort', onAbort, { once: true })
    }
    const capture = (kind: 'out' | 'err', data: Buffer): void => {
      outputBytes += data.length
      if (outputBytes > maxOutputBytes) {
        stopGracefully(`engine output exceeded ${Math.round(maxOutputBytes / 1024 / 1024)} MB`, false)
        return
      }
      if (kind === 'out') out += data.toString('utf8')
      else if (!privateDiagnostics) err += data.toString('utf8')
    }

    const timer = setTimeout(() => {
      const baseMsg = `engine timed out after ${Math.round(timeoutMs / 1000)} seconds`
      stopGracefully(baseMsg, false, true)
    }, timeoutMs)

    child.stdout.on('data', (data: Buffer) => capture('out', data))
    child.stderr.on('data', (data: Buffer) => capture('err', data))
    child.on('error', (error) => fail(`engine failed to start: ${error.message}`))
    child.on('close', () => {
      if (settled || stopping) return
      try {
        const parsed = JSON.parse(out.trim()) as T & { warnings?: string; result?: unknown }
        // Selected-file diagnostics may contain private text. Only a checked result or a fixed code can leave this process.
        if (privateDiagnostics) {
          if (parsed.ok === true) finish({ ok: true, result: parsed.result } as unknown as T)
          else if (inspection && parsed.error === 'ACCESSIBILITY_SOURCE_CHANGED')
            finish({ ok: false, error: 'ACCESSIBILITY_SOURCE_CHANGED' } as T)
          else fail(typeof parsed.error === 'string' ? parsed.error : '')
          return
        }
        // stderr used to be read only when stdout failed to parse, so a
        // dependency's loud, correct warning about data loss (pikepdf's
        // PageCopyWarning on dropped form fields) reached nobody for as long
        // as the call "succeeded". Carry it on the result instead.
        const warned = err.trim()
        if (warned && parsed.warnings === undefined) parsed.warnings = warned.slice(0, 2000)
        finish(parsed)
      } catch {
        fail(`engine returned no JSON: ${(err || out).slice(0, 500)}`)
      }
    })
    child.stdin.on('error', (error) => fail(`engine input failed: ${error.message}`))
    child.stdin.end(JSON.stringify(options.command))
  })
}
