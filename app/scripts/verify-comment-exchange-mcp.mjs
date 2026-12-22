/**
 * Standalone public MCP regression for comment status and XFDF round trips.
 *
 * Uses the existing isolated-agent-access helper, @modelcontextprotocol/sdk
 * stdio client, and compiled app/out/mcp-server.cjs with WPT_NO_LIVE=1 and
 * synthetic PDFs only. No live binder, no external access, no new dependencies.
 *
 * Usage:
 *   npm --prefix app run build:mcp
 *   node app/scripts/verify-comment-exchange-mcp.mjs
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-comment-exchange-mcp-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-comment-exchange-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const WRONG_SHA = '0'.repeat(64)

function runPyJson(script, args) {
  const run = spawnSync(PY, ['-c', script, ...args], {
    cwd: ENGINE,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: ENGINE },
    maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return JSON.parse(run.stdout.trim())
}

let client
try {
  // 1. Generate synthetic 4-page binder-style fixture with shared /NM on pages 1, 2, 4
  //    plus ordinary reply chains on pages 1 and 4, and distinct note on page 3.
  const binder4 = path.join(root, 'binder4.pdf')
  const unnamed2 = path.join(root, 'unnamed2.pdf')
  const outsidePdf = path.join(deniedRoot, 'outside.pdf')

  const setup = runPyJson(`
import json, sys
from hashlib import sha256
from pathlib import Path
import pikepdf
from pikepdf import Array, Dictionary, Name
from workpaper_engine.source_comments import source_comments

binder_path = Path(sys.argv[1])
unnamed_path = Path(sys.argv[2])

def make_note(pdf, page_obj, rect, contents, author, *, nm=None, irt=None):
    fields = dict(Type=Name.Annot, Subtype=Name.Text, Rect=Array(rect),
                  Contents=contents, T=author, F=4, P=page_obj)
    if nm is not None:
        fields["NM"] = nm
    if irt is not None:
        fields["IRT"] = irt
        fields["RT"] = Name.R
    return pdf.make_indirect(Dictionary(**fields))

with pikepdf.Pdf.new() as pdf:
    pages = [pdf.add_blank_page() for _ in range(4)]
    p1_parent = make_note(pdf, pages[0].obj, [72, 700, 92, 720], "Shared binder note P1", "Preparer", nm="binder-shared-note")
    p1_reply = make_note(pdf, pages[0].obj, [100, 700, 120, 720], "Reply on page 1", "Senior", nm="binder-reply-1", irt=p1_parent)
    pages[0].obj["/Annots"] = Array([p1_parent, p1_reply])

    p2_parent = make_note(pdf, pages[1].obj, [72, 700, 92, 720], "Shared binder note P2", "Preparer", nm="binder-shared-note")
    pages[1].obj["/Annots"] = Array([p2_parent])

    p3_parent = make_note(pdf, pages[2].obj, [72, 700, 92, 720], "Distinct binder note P3", "Preparer", nm="binder-page3-note")
    pages[2].obj["/Annots"] = Array([p3_parent])

    p4_parent = make_note(pdf, pages[3].obj, [72, 700, 92, 720], "Shared binder note P4", "Preparer", nm="binder-shared-note")
    p4_reply = make_note(pdf, pages[3].obj, [100, 700, 120, 720], "Reply on page 4", "Manager", nm="binder-reply-4", irt=p4_parent)
    pages[3].obj["/Annots"] = Array([p4_parent, p4_reply])
    pdf.save(binder_path)

with pikepdf.Pdf.new() as pdf:
    p0 = pdf.add_blank_page()
    p1 = pdf.add_blank_page()
    n0 = make_note(pdf, p0.obj, [72, 700, 92, 720], "Unnamed parent P1", "Alice")
    r0 = make_note(pdf, p0.obj, [100, 700, 120, 720], "Unnamed reply P1", "Bob", irt=n0)
    s0 = make_note(pdf, p0.obj, [160, 700, 180, 720], "Unnamed sibling P1", "Carol")
    s1 = make_note(pdf, p1.obj, [72, 700, 92, 720], "Unnamed sibling P2", "Dave")
    p0.obj["/Annots"] = Array([n0, r0, s0])
    p1.obj["/Annots"] = Array([s1])
    pdf.save(unnamed_path)

u_sha = sha256(unnamed_path.read_bytes()).hexdigest()
u_rows = source_comments({"path": str(unnamed_path), "pages": [0], "expected_sha256": u_sha})["pages"][0]["rows"]
p0_id = next(r["id"] for r in u_rows if r["slot"] == 0)

print(json.dumps({
    "binderSha": sha256(binder_path.read_bytes()).hexdigest(),
    "unnamedSha": u_sha,
    "unnamedP0Id": p0_id,
}))
`, [binder4, unnamed2])

  writeFileSync(outsidePdf, readFileSync(binder4))
  const binderOrigSha = setup.binderSha
  const unnamedOrigSha = setup.unnamedSha

  client = new Client({ name: 'verify-comment-exchange-mcp', version: '1.0.0' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: {
      ...process.env,
      ...access.env,
      WPT_NO_LIVE: '1',
      LEDGERPDF_TOOLS: '',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json')
    }
  }))

  const names = (await client.listTools()).tools.map((t) => t.name)
  for (const name of ['pdf_read_comment_statuses', 'pdf_set_comment_status', 'pdf_export_xfdf', 'pdf_import_xfdf']) {
    assert.ok(names.includes(name), `missing MCP tool: ${name}`)
  }

  async function callJson(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const text = (reply.content ?? []).map((p) => p.text ?? '').join('\n')
    if (reply.isError) return { isError: true, text, json: null }
    return { isError: false, text, json: JSON.parse(text) }
  }

  // 2. Binder 4-page serial decisions with shared /NM on pages 1, 2, 4
  const decisions = [
    { page_index: 0, parent_name: 'binder-shared-note', status: 'Accepted', author: 'Agent Reviewer P1' },
    { page_index: 1, parent_name: 'binder-shared-note', status: 'Rejected', author: 'Agent Reviewer P2' },
    { page_index: 2, parent_name: 'binder-page3-note', status: 'Cancelled', author: 'Agent Reviewer P3' },
    { page_index: 3, parent_name: 'binder-shared-note', status: 'Completed', author: 'Agent Reviewer P4' }
  ]

  let currentPdf = binder4
  let currentSha = binderOrigSha
  const stepPaths = []
  for (let i = 0; i < decisions.length; i += 1) {
    const out = path.join(root, `binder-step-${i + 1}.pdf`)
    const res = await callJson('pdf_set_comment_status', {
      path: currentPdf,
      output_path: out,
      ...decisions[i],
      expected_sha256: currentSha
    })
    assert.equal(res.isError, false, res.text)
    assert.equal(res.json.state, decisions[i].status)
    assert.equal(res.json.author, decisions[i].author)
    stepPaths.push(out)
    currentPdf = out
    currentSha = sha(out)
  }

  const readBefore = await callJson('pdf_read_comment_statuses', {
    path: currentPdf,
    expected_sha256: currentSha
  })
  assert.equal(readBefore.isError, false, readBefore.text)
  const historyEntries = Object.values(readBefore.json.historyByParent)
  assert.equal(historyEntries.length, 4, 'same-named parents on pages 1, 2, 4 must not collapse')
  const byPage = new Map(historyEntries.map((list) => [list[0].parentPageIndex, list[0]]))
  for (const d of decisions) {
    const item = byPage.get(d.page_index)
    assert.ok(item, `missing history entry for page ${d.page_index}`)
    assert.equal(item.state, d.status)
    assert.equal(item.author, d.author)
    assert.equal(item.parentSlot, 0)
    assert.match(item.parentId, /^[0-9a-f]{64}$/)
  }

  // Export XFDF from step 4 and verify parent-page qualification
  const binderXfdf = path.join(root, 'binder4.xfdf')
  const expBinder = await callJson('pdf_export_xfdf', {
    path: currentPdf,
    output_path: binderXfdf,
    expected_sha256: currentSha
  })
  assert.equal(expBinder.isError, false, expBinder.text)
  assert.equal(expBinder.json.exportedCount, 10) // 4 parents + 2 ordinary replies + 4 status replies
  const binderXfdfText = readFileSync(binderXfdf, 'utf8')
  assert.ok(binderXfdfText.includes('parent-page="0"'), 'expected parent-page=0 qualification')
  assert.ok(binderXfdfText.includes('parent-page="1"'), 'expected parent-page=1 qualification')
  assert.ok(binderXfdfText.includes('parent-page="3"'), 'expected parent-page=3 qualification')

  // Import into original binder4.pdf, then replay into imported1.pdf
  const imported1 = path.join(root, 'binder4-imported-1.pdf')
  const imp1 = await callJson('pdf_import_xfdf', {
    path: binder4,
    xfdf_path: binderXfdf,
    output_path: imported1,
    strict: true,
    expected_sha256: binderOrigSha
  })
  assert.equal(imp1.isError, false, imp1.text)
  assert.equal(imp1.json.importedCount, 4) // 4 status replies added; 4 parents + 2 replies skipped
  assert.equal(imp1.json.skippedDuplicatesCount, 6)

  const imported2 = path.join(root, 'binder4-imported-2.pdf')
  const imp2 = await callJson('pdf_import_xfdf', {
    path: imported1,
    xfdf_path: binderXfdf,
    output_path: imported2,
    strict: true,
    expected_sha256: sha(imported1)
  })
  assert.equal(imp2.isError, false, imp2.text)
  assert.equal(imp2.json.importedCount, 0)
  assert.equal(imp2.json.skippedDuplicatesCount, 10)

  const readAfter = await callJson('pdf_read_comment_statuses', {
    path: imported2,
    expected_sha256: sha(imported2)
  })
  assert.equal(readAfter.isError, false, readAfter.text)
  assert.equal(Object.keys(readAfter.json.historyByParent).length, 4)

  // Independently inspect step4, imported1, and imported2 via pikepdf
  for (const candidate of [currentPdf, imported1, imported2]) {
    const check = runPyJson(`
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    counts = [len(pg.obj["/Annots"]) for pg in pdf.pages]
    assert counts == [3, 2, 2, 3], f"unexpected counts: {counts}"
    expected_states = ["Accepted", "Rejected", "Cancelled", "Completed"]
    expected_authors = ["Agent Reviewer P1", "Agent Reviewer P2", "Agent Reviewer P3", "Agent Reviewer P4"]
    for p_idx, pg in enumerate(pdf.pages):
        annots = pg.obj["/Annots"]
        parent = annots[0]
        # Verify ordinary replies on pages 1 and 4 point to exact parent object
        if p_idx in (0, 3):
            reply = annots[1]
            assert reply["/IRT"].objgen == parent.objgen
            assert str(reply["/RT"]) == "/R"
            status_annot = annots[2]
        else:
            status_annot = annots[1]
        assert status_annot["/IRT"].objgen == parent.objgen
        assert str(status_annot["/RT"]) == "/R"
        assert str(status_annot["/StateModel"]) == "Review"
        assert str(status_annot["/State"]) == expected_states[p_idx]
        assert str(status_annot["/T"]) == expected_authors[p_idx]
    print(json.dumps({"ok": True, "counts": counts}))
`, [candidate])
    assert.equal(check.ok, true)
  }
  assert.equal(sha(binder4), binderOrigSha, 'original binder4.pdf modified!')

  // 3. Unnamed sibling round-trip over MCP
  const uXfdf = path.join(root, 'unnamed2.xfdf')
  const uExp = await callJson('pdf_export_xfdf', {
    path: unnamed2,
    output_path: uXfdf,
    expected_sha256: unnamedOrigSha
  })
  assert.equal(uExp.isError, false, uExp.text)
  assert.equal(uExp.json.exportedCount, 4)

  const uStatus = path.join(root, 'unnamed2-status.pdf')
  const uSet = await callJson('pdf_set_comment_status', {
    path: unnamed2,
    output_path: uStatus,
    page_index: 0,
    parent_id: setup.unnamedP0Id,
    status: 'Rejected',
    author: 'Agent Sibling Checker',
    expected_sha256: unnamedOrigSha
  })
  assert.equal(uSet.isError, false, uSet.text)

  const uImp1 = path.join(root, 'unnamed2-imp1.pdf')
  const uR1 = await callJson('pdf_import_xfdf', {
    path: uStatus,
    xfdf_path: uXfdf,
    output_path: uImp1,
    strict: true,
    expected_sha256: sha(uStatus)
  })
  assert.equal(uR1.isError, false, uR1.text)
  assert.equal(uR1.json.importedCount, 0)
  assert.equal(uR1.json.skippedDuplicatesCount, 4)

  const uImp2 = path.join(root, 'unnamed2-imp2.pdf')
  const uR2 = await callJson('pdf_import_xfdf', {
    path: uImp1,
    xfdf_path: uXfdf,
    output_path: uImp2,
    strict: true,
    expected_sha256: sha(uImp1)
  })
  assert.equal(uR2.isError, false, uR2.text)
  assert.equal(uR2.json.importedCount, 0)
  assert.equal(uR2.json.skippedDuplicatesCount, 4)

  const uCheck = runPyJson(`
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    p0 = pdf.pages[0].obj["/Annots"]
    p1 = pdf.pages[1].obj["/Annots"]
    assert len(p0) == 4 and len(p1) == 1
    assert p0[1]["/IRT"].objgen == p0[0].objgen
    assert p0[3]["/IRT"].objgen == p0[0].objgen
    nms = [str(p0[0]["/NM"]), str(p0[1]["/NM"]), str(p0[2]["/NM"]), str(p1[0]["/NM"])]
    assert len(set(nms)) == 4 and all(n.startswith("lpdf-") for n in nms)
    print(json.dumps({"ok": True, "counts": [len(p0), len(p1)]}))
`, [uImp2])
  assert.equal(uCheck.ok, true)
  assert.equal(sha(unnamed2), unnamedOrigSha, 'original unnamed2.pdf modified!')

  // 4. Refusals without output
  const badOut1 = path.join(root, 'refused-sha-status.pdf')
  const badOut2 = path.join(root, 'refused-sha-export.xfdf')
  const badOut3 = path.join(root, 'refused-sha-import.pdf')
  const badOut4 = path.join(root, 'refused-impersonation.pdf')
  const badOut5 = path.join(root, 'refused-tampered.pdf')
  const badOut6 = path.join(root, 'refused-xxe.pdf')
  const badOut7 = path.join(root, 'refused-outside.pdf')

  const rShaRead = await callJson('pdf_read_comment_statuses', { path: binder4, expected_sha256: WRONG_SHA })
  assert.equal(rShaRead.isError, true)
  assert.match(rShaRead.text, /SOURCE_CHANGED/)

  const rShaSet = await callJson('pdf_set_comment_status', {
    path: binder4, output_path: badOut1, page_index: 0, parent_name: 'binder-shared-note',
    status: 'Accepted', author: 'Agent Reviewer', expected_sha256: WRONG_SHA
  })
  assert.equal(rShaSet.isError, true)
  assert.match(rShaSet.text, /SOURCE_CHANGED/)
  assert.equal(existsSync(badOut1), false)

  const rShaExp = await callJson('pdf_export_xfdf', { path: binder4, output_path: badOut2, expected_sha256: WRONG_SHA })
  assert.equal(rShaExp.isError, true)
  assert.match(rShaExp.text, /SOURCE_CHANGED/)
  assert.equal(existsSync(badOut2), false)

  const rShaImp = await callJson('pdf_import_xfdf', {
    path: binder4, xfdf_path: binderXfdf, output_path: badOut3, expected_sha256: WRONG_SHA
  })
  assert.equal(rShaImp.isError, true)
  assert.match(rShaImp.text, /SOURCE_CHANGED/)
  assert.equal(existsSync(badOut3), false)

  const rHuman = await callJson('pdf_set_comment_status', {
    path: binder4, output_path: badOut4, page_index: 0, parent_name: 'binder-shared-note',
    status: 'Accepted', author: 'Scott Edwards', expected_sha256: binderOrigSha
  })
  assert.equal(rHuman.isError, true)
  assert.match(rHuman.text, /AGENT_ATTRIBUTION_REQUIRED/)
  assert.equal(existsSync(badOut4), false)

  const tamperedXfdf = path.join(root, 'tampered.xfdf')
  writeFileSync(tamperedXfdf, binderXfdfText.replace('Shared binder note P2', 'Tampered binder note P2'))
  const rTamper = await callJson('pdf_import_xfdf', {
    path: binder4, xfdf_path: tamperedXfdf, output_path: badOut5, expected_sha256: binderOrigSha
  })
  assert.equal(rTamper.isError, true)
  assert.match(rTamper.text, /IDENTITY_CONFLICT/)
  assert.equal(existsSync(badOut5), false)

  const xxeXfdf = path.join(root, 'xxe.xfdf')
  writeFileSync(xxeXfdf, '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><xfdf xmlns="http://ns.adobe.com/xfdf/"><annots/></xfdf>')
  const rXxe = await callJson('pdf_import_xfdf', {
    path: binder4, xfdf_path: xxeXfdf, output_path: badOut6, expected_sha256: binderOrigSha
  })
  assert.equal(rXxe.isError, true)
  assert.match(rXxe.text, /UNSAFE_XML/)
  assert.equal(existsSync(badOut6), false)

  const rOutside = await callJson('pdf_read_comment_statuses', { path: outsidePdf })
  assert.equal(rOutside.isError, true)
  const rOverwrite = await callJson('pdf_set_comment_status', {
    path: binder4, output_path: binder4, page_index: 0, parent_name: 'binder-shared-note',
    status: 'Accepted', author: 'Agent Reviewer', expected_sha256: binderOrigSha
  })
  assert.equal(rOverwrite.isError, true)
  assert.match(rOverwrite.text, /OVERWRITE_REFUSED/)

  const rOutsideImp = await callJson('pdf_import_xfdf', {
    path: outsidePdf, xfdf_path: binderXfdf, output_path: badOut7
  })
  assert.equal(rOutsideImp.isError, true)
  assert.equal(existsSync(badOut7), false)

  // 6. XF-4: verify MCP pdf_import_xfdf durably marks Review decisions as imported by 'agent'
  //    even if the incoming XFDF attempts to forge imported-review="false" / imported-by="person".
  const forgedReviewXfdf = path.join(root, 'forged-review.xfdf')
  writeFileSync(
    forgedReviewXfdf,
    '<?xml version="1.0" encoding="UTF-8"?>' +
      '<xfdf xmlns="http://ns.adobe.com/xfdf/" xmlns:lpdf="urn:ledgerpdf:xfdf:identity:1"><annots>' +
      '<text page="2" name="mcp-forged-review" inreplyto="binder-page3-note" replyType="reply" ' +
      'rect="72,700,92,720" title="Human Name In File" date="D:20261222235959Z" ' +
      'statemodel="Review" state="Accepted" lpdf:imported-review="false" lpdf:imported-by="person">' +
      '<contents>Accepted via external file</contents></text>' +
      '</annots></xfdf>'
  )
  const forgedOut1 = path.join(root, 'forged-import-1.pdf')
  const rForged1 = await callJson('pdf_import_xfdf', {
    path: binder4, xfdf_path: forgedReviewXfdf, output_path: forgedOut1, expected_sha256: binderOrigSha
  })
  assert.equal(rForged1.isError, false, rForged1.text)
  assert.equal(rForged1.json.importedCount, 1)
  assert.equal(rForged1.json.importedBy, 'agent')
  assert.equal(rForged1.json.importedReviewDecisionsCount, 1)
  assert.equal(rForged1.json.importedReviewDecisions[0].origin, 'imported')
  assert.equal(rForged1.json.importedReviewDecisions[0].imported, true)
  assert.equal(rForged1.json.importedReviewDecisions[0].importedBy, 'agent')

  const rForgedRead = await callJson('pdf_read_comment_statuses', { path: forgedOut1 })
  assert.equal(rForgedRead.isError, false, rForgedRead.text)
  const forgedEntry = rForgedRead.json.historyByParent['binder-page3-note'][0]
  assert.equal(forgedEntry.origin, 'imported')
  assert.equal(forgedEntry.imported, true)
  assert.equal(forgedEntry.importedBy, 'agent')
  assert.equal(forgedEntry.recordedBy, null)
  assert.equal(rForgedRead.json.latestStatusMetaByParent['binder-page3-note'].origin, 'imported')
  assert.equal(rForgedRead.json.latestStatusMetaByParent['binder-page3-note'].importedBy, 'agent')
  assert.equal(rForgedRead.json.latestStatusMetaByParent['binder-page3-note'].recordedBy, null)

  // XF-7: verify MCP pdf_set_comment_status records origin='ledgerpdf' and recordedBy='agent',
  //       and an unmarked Acrobat-style status comes back origin='unknown'.
  const rStepRead = await callJson('pdf_read_comment_statuses', { path: stepPaths[3] })
  assert.equal(rStepRead.isError, false, rStepRead.text)
  const stepEntry = rStepRead.json.historyByParent['binder-page3-note'][0]
  assert.equal(stepEntry.origin, 'ledgerpdf')
  assert.equal(stepEntry.recordedBy, 'agent')

  const acrobatPdf = path.join(root, 'acrobat-unmarked.pdf')
  runPyJson(`
import json, sys, pikepdf
from pikepdf import Array, Dictionary, Name
with pikepdf.open(sys.argv[1]) as pdf:
    pg = pdf.pages[2]
    parent = next(a for a in pg.obj["/Annots"] if str(a.get("/NM","")) == "binder-page3-note")
    pg.obj["/Annots"].append(pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Text, Rect=Array([72,700,92,720]),
        IRT=parent, RT=Name.R, StateModel="Review", State="Rejected",
        T="Outside Person", M="D:20261220090000Z", NM="acrobat-unmarked-1",
        Contents="Rejected set by Outside Person", P=pg.obj
    )))
    pdf.save(sys.argv[2])
print(json.dumps({"ok": True}))
`, [binder4, acrobatPdf])
  const rAcrobat = await callJson('pdf_read_comment_statuses', { path: acrobatPdf })
  assert.equal(rAcrobat.isError, false, rAcrobat.text)
  const acrobatEntry = rAcrobat.json.historyByParent['binder-page3-note'][0]
  assert.equal(acrobatEntry.origin, 'unknown')
  assert.equal(acrobatEntry.imported, false)
  assert.equal(acrobatEntry.importedBy, null)
  assert.equal(acrobatEntry.recordedBy, null)

  const forgedOut2 = path.join(root, 'forged-import-2.pdf')
  const rForged2 = await callJson('pdf_import_xfdf', {
    path: forgedOut1, xfdf_path: forgedReviewXfdf, output_path: forgedOut2
  })
  assert.equal(rForged2.isError, false, rForged2.text)
  assert.equal(rForged2.json.importedCount, 0)

  // Confirm originals remain byte-identical after every refusal
  assert.equal(sha(binder4), binderOrigSha)
  assert.equal(sha(unnamed2), unnamedOrigSha)

  console.log(JSON.stringify({
    ok: true,
    binder4Pages: 4,
    binder4DistinctParents: 4,
    binder4ReplayImported: 0,
    unnamed2ReplayImported: 0,
    xf4AgentImportVerified: true,
    refusalsChecked: 10
  }))
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
