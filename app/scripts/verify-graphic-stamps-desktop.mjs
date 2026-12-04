/** Synthetic binder and PNG for hidden, real-control graphic stamp acceptance. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'
import { buildPython } from './lib/build-python.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.dirname(APP)
const outRoot = path.join(REPO, 'spike', 'out')
mkdirSync(outRoot, { recursive: true })
const out = mkdtempSync(path.join(outRoot, 'graphic-desktop-'))
const binder = path.join(out, 'editable.pdf')
const artwork = path.join(out, 'graphic.png')
const library = path.join(out, 'graphic.wptstamps.json')
const fixture = spawnSync(buildPython(), ['-c', `
import sys
from pathlib import Path
from PIL import Image, ImageDraw, PngImagePlugin
from reportlab.pdfgen.canvas import Canvas
root = Path(sys.argv[1])
pdf = Canvas(str(root/'source.pdf'), pagesize=(612,792))
pdf.drawString(80, 680, 'Synthetic graphic stamp review page')
pdf.save()
image = Image.new('RGBA', (80,40), (0,0,0,0))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((2,2,77,37), radius=8, fill=(22,97,170,170), outline=(12,55,110,255), width=2)
draw.ellipse((10,9,30,29), fill=(240,230,120,255))
metadata = PngImagePlugin.PngInfo()
metadata.add_text('Original private file', 'This metadata must be discarded')
image.save(root/'graphic.png', pnginfo=metadata)
`, out], { cwd: APP, encoding: 'utf8' })
assert.equal(fixture.status, 0, fixture.stderr)

const transport = new StdioClientTransport({
  command: process.execPath, args: [path.join(APP, 'out', 'mcp-server.cjs')],
  env: { ...process.env, ...isolatedAgentAccess(path.join(out, 'agent-profile'), [out]).env, WPT_NO_LIVE: '1' }
})
const client = new Client({ name: 'graphic-desktop-fixture', version: '1' })
try {
  await client.connect(transport)
  const call = async (name, args = {}) => {
    const result = await client.callTool({ name, arguments: args })
    const body = (result.content ?? []).map((part) => part.text ?? '').join('\n')
    assert.equal(!!result.isError, false, `${name}: ${body}`)
    return body
  }
  await call('binder_new')
  await call('binder_add_pdfs', { paths: [path.join(out, 'source.pdf')] })
  await call('binder_set_reviewer', { initials: 'QA' })
  await call('binder_save', { path: binder })
} finally {
  await transport.close()
}

const check = spawnSync('python3', [path.join(APP, 'scripts', 'verify-graphic-stamps-desktop.py'), binder, artwork, library], {
  cwd: APP, encoding: 'utf8', timeout: 180_000,
  env: { ...process.env, PYTHONPATH: path.join(APP, 'scripts') }
})
if (check.stdout) process.stdout.write(check.stdout)
if (check.stderr) process.stderr.write(check.stderr)
assert.equal(check.status, 0, `Hidden graphic stamp acceptance failed; evidence: ${out}`)
console.log(`PASS hidden graphic stamp desktop: ${out}`)
