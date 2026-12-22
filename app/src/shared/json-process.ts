import { spawn } from 'node:child_process'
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
  const envProdTimeout = Number(process.env.WPT_PRODUCTION_TIMEOUT_MS || '')
  const prodTimeoutMs = Number.isFinite(envProdTimeout) && envProdTimeout > 0 ? envProdTimeout : 30 * 60_000
  const privateDiagnostics = inspection || properties
  const timeoutMs = options.timeoutMs ?? (inspection ? 30_000 : properties ? 60_000 : productionBatch ? prodTimeoutMs : 5 * 60_000)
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

    const finish = (value: T): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }
    const fail = (error: string): void => {
      const safeError = inspection ? 'ACCESSIBILITY_OPERATION_REFUSED' : properties ? documentPropertiesErrorCode(error) : error
      finish({ ok: false, error: safeError } as T)
    }
    const capture = (kind: 'out' | 'err', data: Buffer): void => {
      outputBytes += data.length
      if (outputBytes > maxOutputBytes) {
        child.kill(inspection ? 'SIGKILL' : undefined)
        return fail(`engine output exceeded ${Math.round(maxOutputBytes / 1024 / 1024)} MB`)
      }
      if (kind === 'out') out += data.toString('utf8')
      else if (!privateDiagnostics) err += data.toString('utf8')
    }

    const timer = setTimeout(() => {
      child.kill(inspection ? 'SIGKILL' : undefined)
      const baseMsg = `engine timed out after ${Math.round(timeoutMs / 1000)} seconds`
      fail(
        name === 'production_workflow_run'
          ? `${baseMsg}. Progress up to the last completed file was saved to the checkpoint; choose Resume to continue.`
          : baseMsg
      )
    }, timeoutMs)

    child.stdout.on('data', (data: Buffer) => capture('out', data))
    child.stderr.on('data', (data: Buffer) => capture('err', data))
    child.on('error', (error) => fail(`engine failed to start: ${error.message}`))
    child.on('close', () => {
      if (settled) return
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
