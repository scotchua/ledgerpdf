/**
 * Headless main-process IPC + MCP check for real PKCS#12 certificate signing (SG-1..SG-8).
 * Exercises `sig:choose_certificate`, `sig:sign_copy_save`, `sig:validate`, password
 * scrubbing, duplicate-field refusal, original preservation, and MCP human-only boundary.
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtemp, readFile, realpath, rm, stat } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const require = createRequire(import.meta.url)
const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')

const root = await realpath(await mkdtemp(path.join(tmpdir(), 'wpt-cert-sig-ipc-')))
const SECRET_PW = 'S3cr3t-IPC-Sentinel-8421!'

function runEngine(command) {
  const proc = spawnSync(PY, ['-m', 'workpaper_engine.cli'], {
    cwd: ENGINE,
    input: JSON.stringify(command),
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  return JSON.parse(proc.stdout)
}

try {
  const srcPdf = path.join(root, 'source.pdf')
  const p12Path = path.join(root, 'signer.p12')
  const outPdf = path.join(root, 'signed.pdf')
  const dupOutPdf = path.join(root, 'dup-should-not-exist.pdf')

  const gen = spawnSync(
    PY,
    [
      '-c',
      `import sys
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

src_pdf, p12_path, pw = sys.argv[1], sys.argv[2], sys.argv[3]
c = canvas.Canvas(src_pdf, pagesize=letter)
c.drawString(72, 720, 'Certificate Signing IPC Synthetic Document')
c.save()

now = datetime.now(timezone.utc)
ca_key = rsa.generate_private_key(65537, 2048)
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'IPC Synthetic CA')])
ca_cert = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
    .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(ca_key, hashes.SHA256()))

key = rsa.generate_private_key(65537, 2048)
ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'IPC Signer – 审阅')])
ee_cert = (x509.CertificateBuilder().subject_name(ee_name).issuer_name(ca_name)
    .public_key(key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
        encipher_only=False, decipher_only=False), critical=True)
    .sign(ca_key, hashes.SHA256()))

data = pkcs12.serialize_key_and_certificates(b'ipc', key, ee_cert, [ca_cert], serialization.BestAvailableEncryption(pw.encode('utf-8')))
open(p12_path, 'wb').write(data)`,
      srcPdf,
      p12Path,
      SECRET_PW
    ],
    { encoding: 'utf-8' }
  )
  assert.equal(gen.status, 0, gen.stderr)
  const originalBytes = await readFile(srcPdf)

  // Bundle main-process IPC handler
  const bundleOut = path.join(root, 'pdf-signatures-main.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/main/pdf-signatures.ts', import.meta.url))],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    outfile: bundleOut,
    external: ['electron'],
    logLevel: 'silent'
  })

  const handlers = new Map()
  const Module = require('node:module')
  const origLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') {
      return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) } }
    }
    return origLoad.call(this, name, parent, isMain)
  }
  const { registerPdfSignaturesIpc } = require(bundleOut)
  Module._load = origLoad

  const allowedInputs = new Set([srcPdf])
  const allowedOutputs = new Set([outPdf, dupOutPdf])
  registerPdfSignaturesIpc({
    assertTrusted: () => {},
    assertReadable: (p) => assert(allowedInputs.has(path.resolve(p)), `unreadable: ${p}`),
    assertWritable: (p) => assert(allowedOutputs.has(path.resolve(p)), `unwritable: ${p}`),
    allowInput: (p) => allowedInputs.add(path.resolve(p)),
    allowOutput: (p) => allowedOutputs.add(path.resolve(p)),
    dialog: {
      showSaveDialog: async () => ({ canceled: false, filePath: outPdf }),
      showOpenDialog: async () => ({ canceled: false, filePaths: [p12Path] })
    },
    hiddenDevTest: true,
    runEngine: async (cmd) => runEngine(cmd)
  })

  const sender = Object.assign(new EventEmitter(), { id: 42 })
  const event = { sender }

  // SG-1: Pick .p12 certificate
  process.env.WPT_DEV_CERT_PATH = p12Path
  const picked = await handlers.get('sig:choose_certificate')(event)
  assert.ok(picked?.certificateId && picked.name === 'signer.p12')

  // SG-2 & SG-5: Wrong password refused without leaking password
  const WRONG_PW = 'Wr0ng-IPC-Pwd-Sentinel-77'
  await assert.rejects(
    handlers.get('sig:sign_copy_save')(event, {
      path: srcPdf,
      certificate_id: picked.certificateId,
      certificate_password: WRONG_PW,
      reason: 'Should fail',
      field_name: 'BadSig'
    }),
    (err) => {
      assert(!String(err.message).includes(WRONG_PW), 'Password leaked in IPC error!')
      assert.match(String(err.message), /INVALID_PASSWORD_OR_PKCS12/)
      return true
    }
  )

  // SG-1, SG-6, SG-8: Real .p12 signing with Unicode reason (en dash, Chinese, parens, backslash)
  const unicodeReason = 'Approved – 审阅批准 (draft) C:\\work\\test'
  const signed = await handlers.get('sig:sign_copy_save')(event, {
    path: srcPdf,
    certificate_id: picked.certificateId,
    certificate_password: SECRET_PW,
    reason: unicodeReason,
    field_name: 'CertSig1',
    docmdp_p: 2
  })
  assert.equal(signed.cancelled, false)
  assert.equal(signed.result.ephemeralSyntheticIdentity, false)
  assert.match(signed.result.certificateIssuer, /IPC Synthetic CA/)
  assert.match(signed.result.trustDisclosure, /trust list/i)
  const outBytes = await readFile(outPdf)
  assert(!outBytes.includes(Buffer.from(SECRET_PW)), 'Password leaked into signed PDF!')
  assert.deepEqual(await readFile(srcPdf), originalBytes, 'Original PDF was modified!')

  // Check validated entry preserves exact Unicode reason & separates integrity from trust
  const val = await handlers.get('sig:validate')(event, { path: outPdf })
  assert.equal(val.signatures[0].integrityValid, true)
  assert.equal(val.signatures[0].trustStatus, 'untrusted_no_trust_store_configured')
  assert.equal(val.signatures[0].reason, unicodeReason)
  assert.match(val.signatures[0].certificate.issuer, /IPC Synthetic CA/)

  // SG-7: Duplicate field name refused with zero output
  await assert.rejects(
    handlers.get('sig:sign_copy')(event, {
      path: outPdf,
      output_path: dupOutPdf,
      certificate_id: picked.certificateId,
      certificate_password: SECRET_PW,
      reason: 'Duplicate field attempt',
      field_name: 'CertSig1'
    }),
    /DUPLICATE_FIELD_NAME/
  )
  await assert.rejects(stat(dupOutPdf), { code: 'ENOENT' })

  // Clear certs & verify stale certificateId is rejected
  await handlers.get('sig:clear_certificates')(event)
  await assert.rejects(
    handlers.get('sig:sign_copy')(event, {
      path: srcPdf,
      output_path: dupOutPdf,
      certificate_id: picked.certificateId,
      certificate_password: SECRET_PW,
      reason: 'Cleared cert'
    }),
    /no longer available/
  )

  // SG-3: Verify compiled MCP server exposes NO signing tool and accepts NO certificate/password
  const orphanPdf = path.join(root, 'orphan-sig.pdf')
  const genOrphan = spawnSync(
    PY,
    [
      '-c',
      `import sys, pikepdf
from pikepdf import Array, Dictionary, Name, String
with pikepdf.new() as pdf:
    pdf.add_blank_page(page_size=(612, 792))
    orphan = pdf.make_indirect(Dictionary(Type=Name('/Sig'), Filter=Name('/Adobe.PPKLite'), SubFilter=Name('/adbe.pkcs7.detached'), ByteRange=Array([0, 10, 20, 10]), Contents=String(b'\\x30\\x00')))
    pdf.Root['/LedgerTestOrphanSig'] = orphan
    pdf.save(sys.argv[1], object_stream_mode=pikepdf.ObjectStreamMode.disable)`,
      orphanPdf
    ],
    { encoding: 'utf-8' }
  )
  assert.equal(genOrphan.status, 0, genOrphan.stderr)

  const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
  const client = new Client({ name: 'sig-mcp-check', version: '1.0.0' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  }))
  try {
    const tools = (await client.listTools()).tools
    const sigTools = tools.filter((t) => /sig|cert/i.test(t.name))
    assert.deepEqual(sigTools.map((t) => t.name), ['pdf_validate_signatures'], `Unexpected signing MCP tools: ${sigTools.map((t) => t.name)}`)
    const props = JSON.stringify(sigTools[0].inputSchema ?? {})
    assert(!/password|certificate|p12|pfx/i.test(props), `Unexpected cert/password parameter on ${sigTools[0].name}: ${props}`)

    // SIGN-1a: Verify agent validation output surfaces unaccounted signature data explicitly
    const mcpVal = await client.callTool({ name: 'pdf_validate_signatures', arguments: { path: orphanPdf } })
    assert(!mcpVal.isError, `Expected validation result for orphan sig PDF, got error: ${JSON.stringify(mcpVal)}`)
    const mcpJson = JSON.parse(mcpVal.content[0].text)
    assert.equal(mcpJson.unaccountedSignatureData, true)
    assert.match(String(mcpJson.unaccountedSignatureWarning || ''), /account/i)
    assert.match(String(mcpJson.summary || ''), /unaccounted/i)
    assert.doesNotMatch(String(mcpJson.summary || ''), /no digital signatures/i)
  } finally {
    await client.close().catch(() => {})
  }

  console.log('verify-certificate-signing-ipc: PASS (SG-1..SG-8 IPC + MCP boundary verified)')
} finally {
  delete process.env.WPT_DEV_CERT_PATH
  await rm(root, { recursive: true, force: true })
}
