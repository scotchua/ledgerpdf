/**
 * Hidden Electron desktop verifier for certificate signing (SG-1..SG-8, SIGN-4, SIGN-5, SIGN-6).
 *
 * Uses Electron directly with zero Playwright dependency so it runs identically in
 * macOS, Linux (xvfb-run), and Windows CI. Runs strictly hidden (`WPT_DEV_SHOW_WINDOW=0`)
 * with synthetic temporary certificates only.
 */
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

const RIGHT_PW = 'Desk-CJS-Cert-Pass-482!'
const WRONG_PW = 'Wr0ng-CJS-Sentinel-997!'
const MISMATCH_NAME = 'Someone Else, CPA'
const CERT_CN = 'Avery Real Certificate'
const CA_CN = 'Desktop CJS Synthetic CA'
const UNICODE_REASON = 'Final review \u2013 \u5ba1\u9605\u6279\u51c6 (draft) C:\\work\\test'

function sha256Hex(filePath) {
  return createHash('sha256').update(fs.readFileSync(filePath)).digest('hex')
}

function pdfsigRequired() {
  const ci = String(process.env.CI || '').toLowerCase()
  const req = String(process.env.WPT_REQUIRE_PDFSIG || '').toLowerCase()
  return ci === '1' || ci === 'true' || req === '1' || req === 'true'
}

function runPdfsigCheck(pdfPath) {
  const proc = spawnSync('pdfsig', ['-nocert', pdfPath], { encoding: 'utf-8' })
  if (proc.error && proc.error.code === 'ENOENT') {
    if (pdfsigRequired()) {
      throw new Error('pdfsig is required (CI=true or WPT_REQUIRE_PDFSIG=1) but was not found on PATH.')
    }
    console.warn('verify-certificate-signing-desktop: pdfsig not installed (non-CI skip)')
    return
  }
  if (proc.error) throw proc.error
  const out = `${proc.stdout || ''}${proc.stderr || ''}`
  assert.match(out, /Signature is Valid\./, `pdfsig failed:\n${out}`)
}

function makeFixtures(pyBin, engineDir, srcPdf, p12Path) {
  const code = `
import sys
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

src_pdf, p12_path, pw, cert_cn, ca_cn = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
c = canvas.Canvas(src_pdf, pagesize=letter)
c.setFont("Helvetica", 11)
c.drawString(72, 720, "Synthetic Certificate Signing Desktop Deliverable (CJS)")
c.drawString(72, 700, "Net Total: $45,000.00")
c.save()

now = datetime.now(timezone.utc)
ca_key = rsa.generate_private_key(65537, 2048)
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ca_cn)])
ca_cert = (
    x509.CertificateBuilder()
    .subject_name(ca_name).issuer_name(ca_name)
    .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(ca_key, hashes.SHA256())
)
key = rsa.generate_private_key(65537, 2048)
ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cert_cn)])
ee_cert = (
    x509.CertificateBuilder()
    .subject_name(ee_name).issuer_name(ca_name)
    .public_key(key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(
        x509.KeyUsage(
            digital_signature=True, content_commitment=True, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=False,
            crl_sign=False, encipher_only=False, decipher_only=False,
        ),
        critical=True,
    )
    .sign(ca_key, hashes.SHA256())
)
with open(p12_path, "wb") as f:
    f.write(pkcs12.serialize_key_and_certificates(
        b"desktop-cjs", key, ee_cert, [ca_cert],
        serialization.BestAvailableEncryption(pw.encode("utf-8")),
    ))
`
  const proc = spawnSync(pyBin, ['-c', code, srcPdf, p12Path, RIGHT_PW, CERT_CN, CA_CN], {
    cwd: engineDir,
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  assert.equal(proc.status, 0, proc.stderr || proc.stdout)
}

if (!process.versions.electron) {
  const appDir = path.resolve(__dirname, '..')
  const engineDir = path.resolve(appDir, '../engine')
  const pyBin = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const rendererUrl = pathToFileURL(path.join(appDir, 'out/renderer/index.html')).href
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'lpdf-cert-sig-cjs-'))

  try {
    const srcPdf = path.join(work, 'source.pdf')
    const p12Path = path.join(work, 'signer.p12')
    const badOut = path.join(work, 'bad-should-not-exist.pdf')
    const signedOut = path.join(work, 'signed.pdf')
    makeFixtures(pyBin, engineDir, srcPdf, p12Path)
    const srcHashBefore = sha256Hex(srcPdf)

    // Phase 1: sign unsigned source with wrong-password check, mismatched typed name (SIGN-4), Unicode reason
    const phase1 = spawnSync(electron, [__filename], {
      cwd: appDir,
      stdio: 'inherit',
      timeout: 90000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_OPEN: srcPdf,
        WPT_DEV_CERT_PATH: p12Path,
        WPT_DEV_DELIVERY_SAVE_SEQUENCE: JSON.stringify([badOut, signedOut]),
        WPT_DEV_USERDATA: path.join(work, 'userdata-1'),
        WPT_CERT_SIG_PHASE: 'sign',
        WPT_CERT_SIG_BAD_OUT: badOut,
        WPT_CERT_SIG_SIGNED_OUT: signedOut,
        ELECTRON_RENDERER_URL: rendererUrl
      }
    })
    if (phase1.error) throw phase1.error
    assert.equal(phase1.status, 0, 'Phase 1 (signing) failed')

    assert.equal(sha256Hex(srcPdf), srcHashBefore, 'Original PDF must be unchanged')
    assert.equal(fs.existsSync(badOut), false, 'Wrong password must not create output PDF')
    assert.equal(fs.existsSync(signedOut), true, 'Signed output PDF missing')
    assert.equal(fs.readFileSync(signedOut).includes(Buffer.from(RIGHT_PW)), false, 'Password leaked into signed PDF')

    runPdfsigCheck(signedOut)

    // Phase 2: reopen already-signed PDF and verify SIGN-4 display + SIGN-5 disabled DocMDP control
    const phase2 = spawnSync(electron, [__filename], {
      cwd: appDir,
      stdio: 'inherit',
      timeout: 90000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_OPEN: signedOut,
        WPT_DEV_USERDATA: path.join(work, 'userdata-2'),
        WPT_CERT_SIG_PHASE: 'signed-check',
        ELECTRON_RENDERER_URL: rendererUrl
      }
    })
    if (phase2.error) throw phase2.error
    assert.equal(phase2.status, 0, 'Phase 2 (signed PDF checks) failed')

    // Phase 3: open orphan-signature PDF and verify SIGN-1a alert banner & disabled signing
    const orphanPdf = path.join(work, 'orphan-sig.pdf')
    const genOrphan = spawnSync(
      pyBin,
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
      { cwd: engineDir, encoding: 'utf-8' }
    )
    assert.equal(genOrphan.status, 0, genOrphan.stderr)
    const phase3 = spawnSync(electron, [__filename], {
      cwd: appDir,
      stdio: 'inherit',
      timeout: 90000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_OPEN: orphanPdf,
        WPT_DEV_USERDATA: path.join(work, 'userdata-3'),
        WPT_CERT_SIG_PHASE: 'orphan-check',
        ELECTRON_RENDERER_URL: rendererUrl
      }
    })
    if (phase3.error) throw phase3.error
    assert.equal(phase3.status, 0, 'Phase 3 (unaccounted signature data check) failed')

    console.log('verify-certificate-signing-desktop: PASS (hidden Electron .p12 signing, SIGN-1a, SIGN-4, SIGN-5, hygiene, Unicode reason, pdfsig)')
  } finally {
    fs.rmSync(work, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => {
      run(win).then(
        () => electron.app.exit(0),
        (error) => {
          console.error(error)
          electron.app.exit(1)
        }
      )
    })
  })
  require('../out/main/index.js')
}

async function run(win) {
  const phase = process.env.WPT_CERT_SIG_PHASE
  const evaluate = (code) => win.webContents.executeJavaScript(code)
  async function until(condition, label, maxTicks = 400) {
    for (let i = 0; i < maxTicks; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    const snippet = await evaluate(`document.body ? document.body.innerText.slice(0, 500) : ''`).catch(() => '')
    throw new Error(`Timed out waiting for: ${label}\nPage text: ${snippet}`)
  }
  async function setInputValue(selector, value) {
    await evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) throw new Error('Missing input: ' + ${JSON.stringify(selector)});
      el.focus();
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      setter.call(el, ${JSON.stringify(value)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    })()`)
  }
  async function openSignaturesDialog() {
    await until(`document.querySelectorAll('.page-slot').length === 1`, 'document loaded')
    await until(`!!document.querySelector('.pdf-tools-trigger')`, 'PDF tools button')
    await evaluate(`document.querySelector('.pdf-tools-trigger').click()`)
    await until(`!!document.querySelector('.pdf-signatures-trigger')`, 'Digital Signatures menu item')
    await evaluate(`document.querySelector('.pdf-signatures-trigger').click()`)
    await until(`!!document.querySelector('[role="dialog"][aria-label="Digital Signatures"]')`, 'Digital Signatures dialog')
  }

  await openSignaturesDialog()

  if (phase === 'orphan-check') {
    await until(
      `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]')?.innerText.includes('unaccounted signature data')`,
      'SIGN-1a unaccounted signature data warning'
    )
    const state = await evaluate(`(() => {
      const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
      const signBtn = Array.from(dlg.querySelectorAll('button')).find((b) => b.textContent.includes('Sign separate copy'));
      return {
        text: dlg.innerText,
        signDisabled: signBtn ? signBtn.disabled : null,
        hasAlert: !!dlg.querySelector('[role="alert"]')
      };
    })()`)
    assert.equal(state.hasAlert, true, 'SIGN-1a alert banner missing')
    assert.doesNotMatch(state.text, /This document has no digital signatures/i, 'SIGN-1a must never describe orphan-sig PDF as unsigned')
    assert.equal(state.signDisabled, true, 'SIGN-1a Sign button must be disabled when unaccounted signature data exists')
    return
  }

  if (phase === 'signed-check') {
    await until(
      `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]').innerText.includes('Integrity: VALID')`,
      'existing signature validated'
    )
    const state = await evaluate(`(() => {
      const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
      const sel = dlg.querySelector('select[data-field="later-changes"]');
      const li = dlg.querySelector('li');
      return {
        dlgText: dlg.innerText,
        liText: li ? li.innerText : '',
        docMdpDisabled: sel ? sel.disabled : null,
        docMdpValue: sel ? sel.value : null
      };
    })()`)
    assert.match(state.liText, new RegExp(`Signer:\\s*CN=${CERT_CN}`), `SIGN-4 Signer must be certificate subject: ${state.liText}`)
    assert.match(state.liText, /Name typed by signer \(not verified\): Someone Else, CPA/, `SIGN-4 mismatch label missing: ${state.liText}`)
    assert.equal(state.docMdpDisabled, true, 'SIGN-5 DocMDP select must be disabled on already-signed PDF')
    assert.equal(state.docMdpValue, '', 'SIGN-5 DocMDP value must be blank on already-signed PDF')
    assert.match(state.dlgText, /can only be set with the first signature/i, 'SIGN-5 explanation missing')
    return
  }

  // Phase 1: sign unsigned document
  await until(
    `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]').innerText.includes('no digital signatures')`,
    'unsigned state'
  )
  await evaluate(`(() => {
    const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
    const btn = Array.from(dlg.querySelectorAll('button')).find((b) => b.textContent.includes('Choose .p12'));
    btn.click();
  })()`)
  await until(
    `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]').innerText.includes('signer.p12')`,
    'certificate picked'
  )

  // Wrong password refusal
  await setInputValue('input[aria-label="Certificate password"]', WRONG_PW)
  await evaluate(`(() => {
    const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
    const btn = Array.from(dlg.querySelectorAll('button')).find((b) => b.textContent.includes('Sign separate copy'));
    btn.click();
  })()`)
  await until(
    `document.querySelector('[role="dialog"] [role="alert"]')?.innerText.includes('Could not unlock the certificate file')`,
    'wrong password alert'
  )
  const badAlert = await evaluate(`document.querySelector('[role="dialog"] [role="alert"]').innerText`)
  assert.equal(badAlert.includes(WRONG_PW), false, 'Wrong password leaked into alert')
  assert.equal(/SIG_|PKCS12/.test(badAlert), false, 'The alert shows an error code instead of plain words')
  const clearedPw = await evaluate(`document.querySelector('input[aria-label="Certificate password"]').value`)
  assert.equal(clearedPw, '', 'Password input must clear after failure')

  // Valid signing with mismatched typed name (SIGN-4) and Unicode reason
  await setInputValue('input[aria-label="Certificate password"]', RIGHT_PW)
  await setInputValue('input[aria-label="Signer name"]', MISMATCH_NAME)
  await setInputValue('input[aria-label="Signing reason"]', UNICODE_REASON)
  await setInputValue('input[aria-label="Signature field name"]', 'DesktopCjsSig1')
  await evaluate(`(() => {
    const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
    const btn = Array.from(dlg.querySelectorAll('button')).find((b) => b.textContent.includes('Sign separate copy'));
    btn.click();
  })()`)

  await until(
    `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]').innerText.includes('Integrity: VALID')`,
    'signed copy validated'
  )
  const summary = await evaluate(`(() => {
    const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
    const li = dlg.querySelector('li');
    return { dlgText: dlg.innerText, liText: li ? li.innerText : '' };
  })()`)
  assert.match(summary.dlgText, /Trust:\s*untrusted_no_trust_store_configured/)
  assert.match(summary.dlgText, new RegExp(CA_CN))
  assert.match(summary.dlgText, /DesktopCjsSig1/)
  assert.match(summary.dlgText, /trust list/i)
  assert.equal(summary.dlgText.includes(RIGHT_PW), false, 'Password appeared in dialog text')
  assert.match(summary.liText, new RegExp(`Signer:\\s*CN=${CERT_CN}`), `SIGN-4 failed: ${summary.liText}`)
  assert.match(summary.liText, /Name typed by signer \(not verified\): Someone Else, CPA/, `SIGN-4 mismatch missing: ${summary.liText}`)

  // Re-validate saved copy
  await evaluate(`(() => {
    const dlg = document.querySelector('[role="dialog"][aria-label="Digital Signatures"]');
    const btn = Array.from(dlg.querySelectorAll('button')).find((b) => b.textContent.includes('Re-validate saved copy'));
    btn.click();
  })()`)
  await until(
    `document.querySelector('[role="dialog"][aria-label="Digital Signatures"]').innerText.includes('untrusted_no_trust_store_configured')`,
    're-validated trust disclosure'
  )

  // Escape closes dialog and restores focus to .pdf-tools-trigger
  await evaluate(`document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))`)
  await until(`!document.querySelector('[role="dialog"][aria-label="Digital Signatures"]')`, 'dialog closed on Escape')
  const activeCls = await evaluate(`document.activeElement?.className || ''`)
  assert.match(String(activeCls), /pdf-tools-trigger/, `Expected focus restored to .pdf-tools-trigger, got ${activeCls}`)
}
