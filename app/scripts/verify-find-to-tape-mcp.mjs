/** Public MCP regression for appending verified Find occurrences to an existing tape. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const root = mkdtempSync(path.join(tmpdir(), 'wpt-find-tape-mcp-'))
const require = createRequire(import.meta.url)
const source = path.join(root, 'printed-figures.pdf')
const profile = isolatedAgentAccess(root, [root])
const generated = spawnSync(buildPython(), ['-c', `
from reportlab.pdfgen import canvas
import pikepdf
import sys
c = canvas.Canvas(sys.argv[1], pagesize=(612, 792), pageCompression=0)
c.setFont('Helvetica', 14)
c.drawString(64, 700, 'January invoice 8,175.00')
c.drawString(64, 660, 'February receipt 8,175.00')
c.drawString(64, 620, 'Adjustment (125.00)')
c.drawString(64, 605, 'Signed zero (0.00)')
c.drawString(64, 590, 'Unsupported precision 1.234')
c._code.append('BT /F1 14 Tf 3 Tr 64 580 Td (9,999.00) Tj ET')
c.drawString(64, 540, 'Visible overlap 7,777.00')
overlap_x = 64 + c.stringWidth('Visible overlap ', 'Helvetica', 14)
c._code.append(f'BT /F1 14 Tf 3 Tr {overlap_x:.4f} 540 Td (7,777.00) Tj ET')
c.showPage()
c.drawString(64, 700, 'Rotated rebate (75.00)')
c.showPage()
c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.pages[1].Rotate = 90
    pdf.save(sys.argv[1] + '.rotated')
import os
os.replace(sys.argv[1] + '.rotated', sys.argv[1])
`, source], { encoding: 'utf8' })
assert.equal(generated.status, 0, generated.stderr)

async function verifyLiveRace(hitId) {
  // The controlled sidecar uses a POSIX executable shim. The two simultaneous
  // public MCP calls below still cover serialization on Windows.
  if (process.platform === 'win32') return
  const engineDir = path.resolve(APP, '..', 'engine')
  const probed = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: engineDir, input: JSON.stringify({ cmd: 'probe', path: source }), encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: engineDir }
  })
  assert.equal(probed.status, 0, probed.stderr)
  const probe = JSON.parse(probed.stdout).probe
  const modelPath = path.join(root, 'session-model.cjs')
  const hostPath = path.join(root, 'live-host.cjs')
  const comparePath = path.join(root, 'find-compare.cjs')
  await Promise.all([
    build({ entryPoints: [path.join(APP, 'src/renderer/src/session.ts')], bundle: true,
      platform: 'node', format: 'cjs', outfile: modelPath, logLevel: 'silent' }),
    build({ entryPoints: [path.join(APP, 'src/main/live-host.ts')], bundle: true,
      platform: 'node', format: 'cjs', outfile: hostPath, logLevel: 'silent' }),
    build({ entryPoints: [path.join(APP, 'src/renderer/src/find-tape-comparison.ts')], bundle: true,
      platform: 'node', format: 'cjs', outfile: comparePath, logLevel: 'silent' })
  ])
  const model = require(modelPath)
  const host = require(hostPath)
  const compare = require(comparePath)
  let owned = model.addSource(model.newSession(), probe)
  const pageId = owned.pages[0].id
  const added = model.addTape(owned, { page: pageId, nx: 0.8, ny: 0.4,
    entries: [{ value: 250, op: '+' }], title: 'Race control' })
  owned = added.session
  let revision = 1
  const previousEnv = Object.fromEntries(['HOME', 'USERPROFILE', 'APPDATA', 'XDG_CONFIG_HOME', 'WPT_LIVE_ENDPOINT']
    .map((key) => [key, process.env[key]]))
  Object.assign(process.env, profile.env, { WPT_LIVE_ENDPOINT: path.join(root, 'live-endpoint.json') })
  let liveClient
  try {
    const handle = await host.startLive({
      pull: async () => ({ session: structuredClone(owned), path: null, documentId: 'race-document', revision }),
      push: async (next, _focus, expectedRevision) => {
        if (expectedRevision !== revision) throw new Error('live binder revision changed')
        owned = next
        revision += 1
      }
    })
    const marker = path.join(root, 'evidence-read-pending')
    const release = path.join(root, 'release-evidence-read')
    const wrapper = path.join(root, 'delayed-python')
    const wrapperPy = `${wrapper}.py`
    const quote = (value) => `'${value.replaceAll("'", "'\\''")}'`
    writeFileSync(wrapperPy, `import json, os, subprocess, sys, time\npayload = sys.stdin.read()\ncommand = json.loads(payload)\nif command.get('cmd') == 'text' and command.get('validated_pdf_words'):\n    open(${JSON.stringify(marker)}, 'w').close()\n    for _ in range(400):\n        if os.path.exists(${JSON.stringify(release)}): break\n        time.sleep(0.025)\n    else: raise RuntimeError('test evidence gate timed out')\nreply = subprocess.run([${JSON.stringify(buildPython())}, '-m', 'workpaper_engine.cli'], input=payload, text=True, capture_output=True)\nsys.stdout.write(reply.stdout)\nsys.stderr.write(reply.stderr)\nsys.exit(reply.returncode)\n`)
    writeFileSync(wrapper, `#!/bin/sh\nexec ${quote(buildPython())} ${quote(wrapperPy)} "$@"\n`)
    chmodSync(wrapper, 0o700)
    const childEnv = { ...process.env, ...profile.env,
      WPT_LIVE_ENDPOINT: handle.endpointFile, WPT_ENGINE_PYTHON: wrapper }
    delete childEnv.WPT_NO_LIVE
    liveClient = new Client({ name: 'find-to-tape-live-race', version: '1' })
    await liveClient.connect(new StdioClientTransport({ command: process.execPath,
      args: [path.join(APP, 'out/mcp-server.cjs')], env: childEnv }))
    const status = await liveClient.callTool({ name: 'binder_status', arguments: {} })
    assert.match(status.content.map((part) => part.text ?? '').join('\n'), /LIVE/)
    const pending = liveClient.callTool({ name: 'binder_append_found_figure', arguments: {
      tapeId: added.id, pageId, hitId, amount: '8,175.00', context: 'February receipt'
    } })
    for (let n = 0; n < 400 && !existsSync(marker); n++) await new Promise((resolve) => setTimeout(resolve, 25))
    assert.ok(existsSync(marker), 'evidence extraction reached the controlled pending result')
    // A person edits this very tape while the agent's validated source read is
    // pending. Its revision must win; the stale append must never publish.
    owned = model.updateTape(owned, added.id, { entries: [...owned.tapes[0].entries, { value: 42, op: '+' }] })
    revision += 1
    writeFileSync(release, '')
    const reply = await pending
    assert.equal(reply.isError, true, reply.content.map((part) => part.text ?? '').join('\n'))
    assert.match(reply.content.map((part) => part.text ?? '').join('\n'), /live binder changed/i)
    assert.equal(revision, 2)
    assert.deepEqual(owned.tapes[0].entries.map((entry) => entry.value), [250, 42])
    assert(owned.tapes[0].entries.every((entry) => !('addedBy' in entry)), "a person's lines acquired agent attribution")

    // A normal Find comparison previews the current tape from a validated
    // printed PDF row. A public agent turn then lands while Save's fresh page
    // read is pending. The held preview must never replace the newer tape.
    const checkedText = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
      cwd: engineDir, input: JSON.stringify({ cmd: 'text', path: source, pages: [0],
        words: true, ocr: false, validated_pdf_words: true,
        expected_sha256: probe.fingerprint.sha256 }), encoding: 'utf8',
      env: { ...process.env, PYTHONPATH: engineDir }
    })
    assert.equal(checkedText.status, 0, checkedText.stderr)
    const pageWords = JSON.parse(checkedText.stdout)
    assert.equal(pageWords.ok, true)
    const printed = pageWords.text.pages[0].words.find((word) =>
      word.t === '8,175.00' && word.row?.includes('February receipt'))
    assert.ok(printed, 'real native February source word is missing')
    const stated = { page: pageId, rect: printed.box, text: printed.t,
      context: printed.row, sourceIndex: 0, fingerprint: probe.fingerprint.sha256 }
    const captured = structuredClone(owned)
    const capturedRevision = revision
    const current = () => revision === capturedRevision
    const preview = await compare.previewFindTapeComparison(captured, added.id, stated, {
      isCurrent: current, pageWords: async () => pageWords
    })
    assert.ok('preview' in preview, JSON.stringify(preview))
    assert.equal(preview.preview.supportCents, 29_200)
    let beginRead
    const readStarted = new Promise((resolve) => { beginRead = resolve })
    let releaseRead
    const heldWords = new Promise((resolve) => { releaseRead = resolve })
    const pendingSave = compare.saveFindTapeComparison(captured, added.id, stated, {
      isCurrent: current,
      pageWords: async () => { beginRead(); return heldWords }
    })
    await readStarted
    const agentTurn = await liveClient.callTool({ name: 'binder_append_found_figure', arguments: {
      tapeId: added.id, pageId, hitId, amount: '8,175.00', context: 'February receipt'
    } })
    assert.equal(!!agentTurn.isError, false, agentTurn.content.map((part) => part.text ?? '').join('\n'))
    assert.equal(revision, 3)
    releaseRead(pageWords)
    const staleSave = await pendingSave
    assert.ok('error' in staleSave && /binder changed/i.test(staleSave.error), JSON.stringify(staleSave))
    assert.equal(owned.tapes[0].entries.length, 3)
    assert.equal(owned.tapes[0].footing, undefined)
  } finally {
    if (liveClient) await liveClient.close()
    await host.stopLive()
    for (const [key, value] of Object.entries(previousEnv)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}

const client = new Client({ name: 'find-to-tape-acceptance', version: '1' })
try {
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.join(APP, 'out/mcp-server.cjs')],
    env: { ...process.env, ...profile.env, WPT_NO_LIVE: '1' } }))
  async function call(name, args = {}, error = false) {
    const reply = await client.callTool({ name, arguments: args })
    const body = reply.content.map((part) => part.text ?? '').join('\n')
    assert.equal(!!reply.isError, error, `${name}: ${body}`)
    return body
  }
  const tools = (await client.listTools()).tools
  assert.ok(tools.some((tool) => tool.name === 'binder_append_found_figure'))
  await call('binder_add_pdfs', { paths: [source, source] })
  const ids = [...(await call('binder_status')).matchAll(/^\d+\s+(pg_\d+)\b/gm)].map((hit) => hit[1])
  assert.equal(ids.length, 4, 'two aliases of the same two-page source')
  const [first, rotated, alias] = ids
  await call('binder_add_tape', { pageId: first, nx: 0.8, ny: 0.4,
    entries: [250], title: 'Search selections' })
  const tapeId = (await call('binder_annotations')).match(/\b(tp_\d+)\b/)?.[1]
  assert.ok(tapeId)

  const find = (query, pageId = first) => call('binder_find', { query, pageId })
  const hit = (body, row) => {
    const line = body.split('\n').find((part) => part.includes(row) && /hitId [a-f0-9]{64}/.test(part))
    assert.ok(line, `missing ${row}: ${body}`)
    return line.match(/hitId ([a-f0-9]{64})/)[1]
  }
  const repeated = await find('8,175.00')
  assert.match(repeated, /2 hit\(s\)/)
  const february = hit(repeated, 'February receipt')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: february, amount: '8,175.00'
  }, true), /repeats|unique row/i)
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: february, amount: '8,175.00', context: 'February receipt'
  }), /Added 8,175\.00.*line 2/)
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: february, amount: '8,175.00', context: 'February receipt'
  }, true), /already on the selected tape/)
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: february, amount: '(8,175.00)', context: 'February receipt'
  }, true), /disagrees with the tape amount/)

  const negative = hit(await find('125.00'), 'Adjustment')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: negative, amount: '125.00'
  }, true), /disagrees with the tape amount/)
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: negative, amount: '(125.00)'
  }), /\(-125\.00\)/)
  const zero = hit(await find('0.00'), 'Signed zero')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: zero, amount: '0.00'
  }, true), /disagrees with the tape amount/)
  await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: zero, amount: '(0.00)'
  })
  const precision = hit(await find('1.234'), 'Unsupported precision')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: precision, amount: '1.234'
  }, true), /exact printed amount/)
  await call('binder_rotate_pages', { pageIds: [rotated], degrees: 90 })
  const turned = hit(await find('75.00', rotated), 'Rotated rebate')
  await call('binder_append_found_figure', {
    tapeId, pageId: rotated, hitId: turned, amount: '(75.00)'
  })

  const aliasHit = hit(await find('8,175.00', alias), 'February receipt')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: alias, hitId: aliasHit, amount: '8,175.00', context: 'February receipt'
  }, true), /already on the selected tape/)
  const hidden = hit(await find('9,999.00'), '9,999.00')
  assert.match(await call('binder_read_page', { pageId: first }), /9,999\.00/,
    'ordinary page reading preserves the searchable hidden layer')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: hidden, amount: '9,999.00'
  }, true), /invisible|changed/)
  assert.match(await call('binder_foot', { pageId: first, label: 'Hidden control',
    amounts: ['9,999.00', '1.00'], expectedTotal: '10,000.00', nx: 0.6, ny: 0.75,
    sources: [{ pageId: first, hitId: hidden }, { pageId: first, hitId: february, context: 'February receipt' }]
  }, true), /invisible|changed/)
  const overlay = await find('7,777.00')
  assert.match(overlay, /2 hit\(s\)/)
  const overlayIds = [...overlay.matchAll(/hitId ([a-f0-9]{64})/g)].map((match) => match[1])
  assert.equal(new Set(overlayIds).size, 1, 'exact visible/invisible overlay shares the published ID')
  const overlaidId = hit(overlay, '7,777.00')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: overlaidId, amount: '7,777.00'
  }, true), /ambiguous|invisible/)

  const rows = JSON.parse(await call('binder_tape_rows', { tapeId }))
  assert.equal(rows.rows.length, 5)
  assert.equal(Number(rows.rows[0].amount), 250, 'existing $250 line is retained')
  assert(rows.rows.every((row) => row.addedBy === 'agent'), 'rows the agent created or appended lack attribution')
  assert.equal(rows.rows[1].operation, '+')
  assert.equal(rows.rows[2].operation, '-')
  assert.equal(rows.rows[3].operation, '-')
  assert.equal(rows.rows[4].operation, '-')
  assert.equal(rows.rows[3].amount, '0', 'signed zero retains a subtract operation')
  assert.equal(rows.total, '8225.00')
  assert.match(await call('binder_history'), /Appended \+8,175\.00.*"fingerprint":"[a-f0-9]{64}".*"rect":\[[\d.,]+\].*by agent.*structural — revert cannot undo this/)

  await call('binder_foot', { pageId: first, label: 'Locked control', amounts: ['1', '2'],
    expectedTotal: '3', nx: 0.65, ny: 0.8 })
  const tapeIds = [...(await call('binder_annotations')).matchAll(/\b(tp_\d+)\b/g)].map((match) => match[1])
  const checked = tapeIds.find((id) => id !== tapeId)
  assert.ok(checked)
  assert.match(await call('binder_append_found_figure', {
    tapeId: checked, pageId: first, hitId: february, amount: '8,175.00', context: 'February receipt'
  }, true), /recorded footing comparison/)

  // Refusals leave the working tape untouched. The root file is the live
  // approval record; changing it here exercises the public MCP gate.
  const beforeRefusals = await call('binder_tape_rows', { tapeId })
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [] }))
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: first, hitId: hit(repeated, 'January invoice'), amount: '8,175.00', context: 'January invoice'
  }, true), /no folder has been approved/)
  writeFileSync(profile.rootsFile, JSON.stringify({ roots: [root] }))
  assert.equal(await call('binder_tape_rows', { tapeId }), beforeRefusals)
  // CX50-5: An untitled Letter tape fits 68 lines, including its total.
  const full = Array(68).fill(1)
  await call('binder_add_tape', { pageId: first, nx: 0.5, ny: 0.5, entries: full })
  const fullTapeId = [...(await call('binder_annotations')).matchAll(/\b(tp_\d+)\b/g)].at(-1)[1]
  const fullRows = await call('binder_tape_rows', { tapeId: fullTapeId })
  const creationRefusal = await call('binder_add_tape', { pageId: first, nx: 0.5, ny: 0.5, entries: [...full, 1] }, true)
  const appendRefusal = await call('binder_append_found_figure', { tapeId: fullTapeId, pageId: first,
    hitId: february, amount: '8,175.00', context: 'February receipt' }, true)
  assert.equal(appendRefusal, creationRefusal)
  assert.equal(await call('binder_tape_rows', { tapeId: fullTapeId }), fullRows)
  await verifyLiveRace(february)
  const saved = path.join(root, 'editable-binder.pdf')
  await call('binder_save', { path: saved })
  await call('binder_open', { path: saved })
  const reopenedRows = JSON.parse(await call('binder_tape_rows', { tapeId })).rows
  assert.equal(reopenedRows.length, 5, 'reopen retains the existing $250 and four verified lines')
  assert(reopenedRows.every((row) => row.addedBy === 'agent'),
    'saved/reopened row attribution was changed')
  await call('binder_add_pdfs', { paths: [source] })
  const imported = [...(await call('binder_status')).matchAll(/^\d+\s+(pg_\d+)\b/gm)].map((match) => match[1]).slice(-2)
  assert.equal(imported.length, 2)
  const reimportedFebruary = hit(await find('8,175.00', imported[0]), 'February receipt')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: imported[0], hitId: reimportedFebruary, amount: '8,175.00', context: 'February receipt'
  }, true), /already on the selected tape/)
  const reimportedTurned = hit(await find('75.00', imported[1]), 'Rotated rebate')
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: imported[1], hitId: reimportedTurned, amount: '(75.00)'
  }, true), /already on the selected tape/)
  await call('binder_add_tape', { pageId: imported[0], nx: 0.8, ny: 0.5,
    entries: [0], title: 'Concurrent control' })
  const concurrentTape = [...(await call('binder_annotations')).matchAll(/\b(tp_\d+)\b/g)].at(-1)?.[1]
  assert.ok(concurrentTape)
  const january = hit(await find('8,175.00', imported[0]), 'January invoice')
  const concurrentArgs = { tapeId: concurrentTape, pageId: imported[0], hitId: january,
    amount: '8,175.00', context: 'January invoice' }
  const concurrent = await Promise.all([0, 1].map(() => client.callTool({
    name: 'binder_append_found_figure', arguments: concurrentArgs
  })))
  assert.deepEqual(concurrent.map((reply) => !!reply.isError).sort(), [false, true],
    'the serialized MCP turn accepts one append and rejects the second')
  assert.equal(JSON.parse(await call('binder_tape_rows', { tapeId: concurrentTape })).rows.length, 2)
  const bytes = readFileSync(source)
  writeFileSync(source, Buffer.concat([bytes, Buffer.from('\n% changed source\n')]))
  assert.match(await call('binder_append_found_figure', {
    tapeId, pageId: imported[0], hitId: reimportedFebruary, amount: '8,175.00', context: 'February receipt'
  }, true), /source file changed|source changed/i)
  assert.equal(await call('binder_tape_rows', { tapeId }), beforeRefusals)
  console.log('Find-to-tape MCP: native sign, duplicate, alias, hidden, rotated, locked, grant and stale checks passed')
} finally {
  await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(path.dirname(profile.env.HOME), { recursive: true, force: true })
}
