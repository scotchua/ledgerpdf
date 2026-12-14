#!/usr/bin/env node
/**
 * Localhost-only HTTP server for the Milestone 17 Document Intelligence UI harness.
 * Connects the bundled React UI directly to the real local Python engine (`bridge.py`).
 */

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '../../..');
const engineDir = path.join(repoRoot, 'engine');
const bridgePath = path.join(__dirname, 'bridge.py');
const bundlePath = path.join(__dirname, 'dist/bundle.js');

export function callPythonBridge(payload) {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', [bridgePath], {
      cwd: repoRoot,
      env: { ...process.env, PYTHONPATH: engineDir },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let out = '';
    let err = '';
    child.stdout.on('data', (d) => { out += d.toString(); });
    child.stderr.on('data', (d) => { err += d.toString(); });
    child.on('error', reject);
    child.on('close', (code) => {
      if (code !== 0) {
        reject(new Error(`bridge.py exited ${code}: ${err}`));
        return;
      }
      try {
        resolve(JSON.parse(out));
      } catch (e) {
        reject(new Error(`Invalid JSON from bridge.py: ${out.slice(0, 200)} | stderr: ${err}`));
      }
    });
    child.stdin.write(JSON.stringify(payload));
    child.stdin.end();
  });
}

export function createHarnessServer({ approvedRoots, demoFiles }) {
  return http.createServer(async (req, res) => {
    try {
      if (req.method === 'GET' && (req.url === '/' || req.url === '/index.html')) {
        const html = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>LedgerPDF Document Intelligence Harness</title></head><body style="margin:0"><div id="root"></div><script>window.__DOCINTEL_DEMO_FILES__=${JSON.stringify(demoFiles)};</script><script src="/bundle.js"></script></body></html>`;
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        res.end(html);
        return;
      }
      if (req.method === 'GET' && req.url === '/bundle.js') {
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
        res.end(fs.readFileSync(bundlePath));
        return;
      }
      if (req.method === 'POST' && (req.url === '/api/tool' || req.url === '/api/render-page')) {
        let body = '';
        for await (const chunk of req) body += chunk.toString();
        const parsed = JSON.parse(body || '{}');
        const payload =
          req.url === '/api/tool'
            ? { action: 'invoke', approvedRoots, tool: parsed.tool, args: parsed.args || {} }
            : { action: 'render_page', approvedRoots, path: parsed.path, pageIndex: parsed.pageIndex || 0 };
        const result = await callPythonBridge(payload);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(result));
        return;
      }
      res.writeHead(404);
      res.end('Not found');
    } catch (e) {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: { code: 'HARNESS_ERROR', message: String(e?.message || e) } }));
    }
  });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const port = Number(process.env.PORT || 4177);
  const root = process.env.DOCINTEL_ROOT || path.join(repoRoot, 'tools/document-intelligence/harness/demo_data');
  fs.mkdirSync(root, { recursive: true });
  const server = createHarnessServer({ approvedRoots: [root], demoFiles: [] });
  server.listen(port, '127.0.0.1', () => {
    console.log(`LedgerPDF Document Intelligence offline harness running at http://127.0.0.1:${port}`);
  });
}
