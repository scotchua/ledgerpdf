import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const engine = path.resolve(app, '../engine')
const python = path.join(engine, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const root = mkdtempSync(path.join(os.tmpdir(), 'properties-approved-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'properties-other-'))
const source = path.join(root, 'original.pdf')
const output = path.join(root, 'corrected.pdf')
const access = isolatedAgentAccess(root, [root])
const infoTool = 'inspect_document_properties_for_copy'
const previewTool = 'preview_document_properties_copy'
const saveTool = 'save_document_properties_copy'
const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex')
const client = new Client({name:'document-properties-check', version:'1'})

function runPython(code, ...args) {
  const result = spawnSync(python, ['-c', code, ...args], {cwd: engine, encoding:'utf8'})
  assert.equal(result.status, 0, result.stderr)
}
async function invoke(name, args, expectError = false) {
  const reply = await client.callTool({name, arguments: args})
  const body = reply.content.map(item => item.text || '').join('')
  assert.equal(Boolean(reply.isError), expectError, body)
  assert.doesNotMatch(body, /CANARY|ORIGINAL TITLE|DOCUMENT CONTENT|PRIVATE SUBJECT|Traceback/)
  if (name === 'binder_status' || expectError) return body
  return JSON.parse(body).result
}

try {
  runPython(`
from reportlab.pdfgen.canvas import Canvas
import pikepdf, sys
pdf=Canvas(sys.argv[1],invariant=1)
pdf.setTitle("ORIGINAL TITLE")
pdf.setSubject("PRIVATE SUBJECT")
pdf.drawString(90,720,"DOCUMENT CONTENT")
pdf.showPage()
pdf.save()
with pikepdf.open(sys.argv[1]) as p:
    p.Root.Lang=pikepdf.String("en-US")
    p.Root.ViewerPreferences=pikepdf.Dictionary(DisplayDocTitle=False)
    p.save(sys.argv[2])
`, path.join(root,'seed.pdf'), source)
  const original = sha(source)
  const other = path.join(outside,'outside.pdf')
  copyFileSync(source, other)
  const transport = new StdioClientTransport({ command: process.execPath, args: [path.join(app, 'out/mcp-server.cjs')],
    env: {...process.env, ...access.env, WPT_NO_LIVE:'1'} })
  await client.connect(transport)
  const binder = await invoke('binder_status', {})
  const selected = await invoke(infoTool, {path: source})
  assert.deepEqual(selected, {sha256: original,pageCount:1,titlePresent:true,languagePresent:true,displayDocumentTitle:false})
  await invoke(infoTool, {path:other}, true)
  const reserved = path.join(root,'.A.wpt-working.pdf')
  copyFileSync(source,reserved)
  await invoke(infoTool,{path:reserved},true)
  const input = {path: source, expectedSha256: original, changes: {title:'CANARY Ω',language:'fr-CA'}}
  await invoke(previewTool, {...input,expectedSha256:'f'.repeat(64)}, true)
  await invoke(previewTool, {...input,changes:{language:'en-US'}}, true)
  await invoke(previewTool, {...input,changes:{language:'en-x-local'}}, true)
  const preview = await invoke(previewTool,input)
  assert.deepEqual(preview.changedFields,['title','language'])
  assert.equal(preview.displayDocumentTitle,false)
  assert.equal(preview.sha256,original)
  const save = {path:source,expectedSha256:original,previewId:preview.previewId,outputPath:output}
  await invoke(saveTool,{...save, previewId:'11111111-1111-4111-8111-111111111111'}, true)
  await invoke(saveTool,{...save,outputPath:other}, true)
  await invoke(saveTool,{...save,outputPath:source}, true)
  const collision = path.join(root,'occupied.pdf')
  writeFileSync(collision,'keep')
  await invoke(saveTool,{...save,outputPath:collision},true)
  assert.equal(readFileSync(collision,'utf8'),'keep')
  const deniedOutput = path.join(outside,'denied.pdf')
  await invoke(saveTool,{...save,outputPath:deniedOutput},true)
  assert(!existsSync(deniedOutput))
  writeFileSync(access.rootsFile,JSON.stringify({roots:[]}))
  await invoke(saveTool,save,true)
  assert(!existsSync(output))
  writeFileSync(access.rootsFile,JSON.stringify({roots:[root]}))
  const saved = await invoke(saveTool,save)
  assert.equal(sha(source),original)
  assert.deepEqual(saved,{sourceSha256:original,outputSha256:sha(output),changedFields:['title','language'],pageCount:1})
  runPython(`
import sys,pikepdf,pypdfium2 as pdfium
with pikepdf.open(sys.argv[1]) as p:
    assert str(p.docinfo.Title)=="CANARY Ω" and str(p.Root.Lang)=="fr-CA"
    assert str(p.docinfo.Subject)=="PRIVATE SUBJECT" and p.Root.ViewerPreferences.DisplayDocTitle is False
with pdfium.PdfDocument(sys.argv[1]) as p:
    assert p.get_metadata_value("Title")=="CANARY Ω"
    assert p[0].get_textpage().get_text_bounded().strip()=="DOCUMENT CONTENT"
`,output)
  await invoke(saveTool,{...save,outputPath:path.join(root,'again.pdf')},true)
  const token = await invoke(previewTool,{...input,changes:{title:'CANARY second'}})
  writeFileSync(source, Buffer.concat([readFileSync(source),Buffer.from('\n% new revision')]))
  const staleOutput = path.join(root,'stale.pdf')
  await invoke(saveTool,{...save,previewId:token.previewId,outputPath:staleOutput},true)
  assert(!existsSync(staleOutput))
  assert.equal(await invoke('binder_status',{}),binder)
  console.log('PDF properties public tools passed. Verified privacy, reviewed copy, scoped grants, collisions, stale revisions and unchanged binder.')
} finally {
  await client.close()
  rmSync(root,{recursive:true,force:true})
  rmSync(outside,{recursive:true,force:true})
}
