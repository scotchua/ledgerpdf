import assert from 'node:assert/strict'
import path from 'node:path'
import Module, { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

// LPDF-DP-4 verification: ensure IPC handlers in comment-exchange.ts,
// text-redaction.ts, and pdf-signatures.ts whitelist forwarded fields so a
// renderer request carrying `cmd`, `output_path`, or `actor_kind` cannot
// override the engine command or bypass output path authorization.
const root = path.resolve(import.meta.dirname, '..')
const handlers = new Map()
const fakeElectron = {
  ipcMain: {
    handle(channel, fn) {
      handlers.set(channel, fn)
    }
  }
}

const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

function loadTs(relPath) {
  const fullPath = path.join(root, relPath)
  const { outputFiles } = esbuild.buildSync({
    entryPoints: [fullPath],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    external: ['electron']
  })
  const mod = new Module(fullPath)
  mod.filename = fullPath
  mod.paths = Module._nodeModulePaths(path.dirname(fullPath))
  mod._compile(outputFiles[0].text, fullPath)
  return mod.exports
}

async function main() {
  const engineCalls = []
  const dialogPicked = path.resolve('/tmp/dialog-approved-output.pdf')
  const dialogPickedXfdf = path.resolve('/tmp/dialog-approved-output.xfdf')
  let nextSavePath = dialogPicked

  const deps = {
    assertTrusted: () => undefined,
    assertReadable: () => undefined,
    assertWritable: () => undefined,
    allowInput: () => undefined,
    allowOutput: () => undefined,
    dialog: {
      showSaveDialog: async () => ({ canceled: false, filePath: nextSavePath }),
      showOpenDialog: async () => ({ canceled: false, filePaths: ['/tmp/dialog-picked.xfdf'] })
    },
    hiddenDevTest: false,
    runEngine: async (command) => {
      engineCalls.push(command)
      return { ok: true, result: { source_sha256: '0'.repeat(64) } }
    }
  }

  const { registerCommentExchangeIpc } = loadTs('src/main/comment-exchange.ts')
  const { registerTextRedactionIpc } = loadTs('src/main/text-redaction.ts')
  const { registerPdfSignaturesIpc } = loadTs('src/main/pdf-signatures.ts')

  registerCommentExchangeIpc(deps)
  registerTextRedactionIpc(deps)
  registerPdfSignaturesIpc(deps)

  const evilPath = '/tmp/evil-unchecked-output.pdf'
  const srcPath = '/tmp/authorized-source.pdf'
  const fakeEvent = { sender: { id: 1 } }

  // 1. Read / search / preview / validate handlers must ignore cmd and output_path
  const readCases = [
    ['comments:read_statuses', 'read_comment_statuses'],
    ['redact:search_text', 'search_sensitive_text'],
    ['redact:preview_text', 'redact_sensitive_text_preview'],
    ['sig:validate', 'validate_pdf_signatures']
  ]
  for (const [channel, expectedCmd] of readCases) {
    engineCalls.length = 0
    await handlers.get(channel)(fakeEvent, {
      path: srcPath,
      cmd: 'export',
      output_path: evilPath,
      output: evilPath
    })
    assert.equal(engineCalls.length, 1, channel)
    assert.equal(engineCalls[0].cmd, expectedCmd, `${channel} cmd was overridden`)
    assert.equal(engineCalls[0].output_path, undefined, `${channel} forwarded unchecked output_path`)
    assert.equal(engineCalls[0].output, undefined, `${channel} forwarded unchecked output`)
  }

  // 2. Dialog-backed save handlers must ignore caller cmd, output_path, and actor_kind
  const saveCases = [
    ['comments:set_status_save', 'set_comment_status_copy', dialogPicked, 'human'],
    ['comments:export_xfdf_save', 'export_xfdf', dialogPickedXfdf, undefined],
    ['comments:import_xfdf_save', 'import_xfdf', dialogPicked, undefined],
    ['redact:save_copy', 'redact_sensitive_text_apply', dialogPicked, undefined],
    ['sig:sign_copy_save', 'sign_pdf_copy', dialogPicked, 'human']
  ]
  for (const [channel, expectedCmd, picked, expectedActor] of saveCases) {
    engineCalls.length = 0
    nextSavePath = picked
    await handlers.get(channel)(fakeEvent, {
      path: srcPath,
      cmd: 'export',
      output_path: evilPath,
      actor_kind: 'agent',
      injected_field: 'nope'
    })
    assert.equal(engineCalls.length, 1, channel)
    assert.equal(engineCalls[0].cmd, expectedCmd, `${channel} cmd was overridden`)
    assert.equal(engineCalls[0].output_path, picked, `${channel} output_path was overridden`)
    assert.equal(engineCalls[0].injected_field, undefined, `${channel} forwarded unknown field`)
    if (expectedActor) {
      assert.equal(engineCalls[0].actor_kind, expectedActor, `${channel} actor_kind was overridden`)
    }
  }

  // 3. Direct handlers must ignore caller cmd and actor_kind
  const directCases = [
    ['comments:set_status', 'set_comment_status_copy', 'human'],
    ['comments:export_xfdf', 'export_xfdf', undefined],
    ['comments:import_xfdf', 'import_xfdf', undefined],
    ['redact:apply_text', 'redact_sensitive_text_apply', undefined],
    ['sig:sign_copy', 'sign_pdf_copy', 'human']
  ]
  for (const [channel, expectedCmd, expectedActor] of directCases) {
    engineCalls.length = 0
    await handlers.get(channel)(fakeEvent, {
      path: srcPath,
      output_path: dialogPicked,
      cmd: 'export',
      actor_kind: 'agent',
      injected_field: 'nope'
    })
    assert.equal(engineCalls.length, 1, channel)
    assert.equal(engineCalls[0].cmd, expectedCmd, `${channel} cmd was overridden`)
    assert.equal(engineCalls[0].injected_field, undefined, `${channel} forwarded unknown field`)
    if (expectedActor) {
      assert.equal(engineCalls[0].actor_kind, expectedActor, `${channel} actor_kind was overridden`)
    }
  }

  console.log(JSON.stringify({ ok: true, checkedChannels: readCases.length + saveCases.length + directCases.length }))
}

main()
  .catch((err) => {
    console.error(err)
    process.exitCode = 1
  })
  .finally(() => {
    Module._load = origLoad
  })
