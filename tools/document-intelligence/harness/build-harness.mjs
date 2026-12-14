#!/usr/bin/env node
/**
 * Build and verify the LedgerPDF Document Intelligence TypeScript/React production modules
 * and offline desktop harness (Milestones 28-31 + Milestone 40).
 */

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '../../..');

function candidateNodeModules() {
  const raw = [
    path.join(repoRoot, 'app/node_modules'),
    ...(process.env.NODE_PATH ? process.env.NODE_PATH.split(path.delimiter).filter(Boolean) : []),
    '/app/node_modules',
  ];
  return raw.filter((dir, idx) => dir && raw.indexOf(dir) === idx && fs.existsSync(dir));
}

function resolveModule(name) {
  const candidates = candidateNodeModules();
  for (const base of candidates) {
    const req = createRequire(path.join(base, 'package.json'));
    try {
      return req(name);
    } catch {
      // try next
    }
  }
  throw new Error(`Could not resolve module '${name}' from ${candidates.join(', ')}`);
}

const esbuild = resolveModule('esbuild');
const outDir = path.join(__dirname, 'dist');
fs.mkdirSync(outDir, { recursive: true });

const nodePaths = candidateNodeModules();

// 1. Browser bundle for live offline harness
await esbuild.build({
  entryPoints: [path.join(__dirname, 'entry.tsx')],
  bundle: true,
  platform: 'browser',
  format: 'iife',
  jsx: 'automatic',
  outfile: path.join(outDir, 'bundle.js'),
  nodePaths,
  logLevel: 'info',
});

// 2. Shared TypeScript/Zod MCP contracts
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/shared/document-intelligence/mcp-contracts.ts')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  outfile: path.join(outDir, 'mcp-contracts.cjs'),
  nodePaths,
  logLevel: 'info',
});

// 3. Production Electron Main IPC module (M28)
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/main/document-intelligence.ts')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  external: ['electron'],
  outfile: path.join(outDir, 'main-ipc.cjs'),
  nodePaths,
  logLevel: 'info',
});

// 4. Production MCP Server registrar (M40)
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/mcp/document-intelligence.ts')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  outfile: path.join(outDir, 'mcp-registrar.cjs'),
  nodePaths,
  logLevel: 'info',
});

// 5. Native Calculator Tape & Open Exception Guard Bridge (M31)
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/renderer/src/components/DocumentIntelligence/tape-bridge.ts')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  outfile: path.join(outDir, 'tape-bridge.cjs'),
  nodePaths,
  logLevel: 'info',
});

// 6. Direct-Manipulation Interactive Table Corrector (M30)
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/renderer/src/components/DocumentIntelligence/InteractiveTableCorrector.tsx')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  jsx: 'automatic',
  external: ['react', 'react-dom', 'react/jsx-runtime'],
  outfile: path.join(outDir, 'table-corrector.cjs'),
  nodePaths,
  logLevel: 'info',
});

// 7. Full 15-workflow Workspace SSR bundle (M29)
await esbuild.build({
  entryPoints: [path.join(repoRoot, 'app/src/renderer/src/components/DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  jsx: 'automatic',
  external: ['react', 'react-dom', 'react/jsx-runtime'],
  outfile: path.join(outDir, 'workspace-ssr.cjs'),
  nodePaths,
  logLevel: 'info',
});

console.log('Built all 7 Document Intelligence production bundles cleanly in', outDir);
