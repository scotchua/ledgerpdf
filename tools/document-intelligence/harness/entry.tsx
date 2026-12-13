import React from 'react';
import { createRoot } from 'react-dom/client';
import { DocumentIntelligenceWorkspace } from '../../../app/src/renderer/src/components/DocumentIntelligence/DocumentIntelligenceWorkspace';
import type { DocumentIntelligenceClient } from '../../../app/src/shared/document-intelligence/types';

declare global {
  interface Window {
    __DOCINTEL_DEMO_FILES__?: Array<{ label: string; path: string }>;
  }
}

const client: DocumentIntelligenceClient = {
  async invokeTool(tool, args) {
    const resp = await fetch('/api/tool', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tool, args }),
    });
    return resp.json();
  },
  async renderPagePngDataUrl(path, pageIndex) {
    const resp = await fetch('/api/render-page', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, pageIndex }),
    });
    const data = await resp.json();
    return data.dataUrl || '';
  },
};

const demoFiles = window.__DOCINTEL_DEMO_FILES__ || [];
const mount = document.getElementById('root');
if (mount) {
  createRoot(mount).render(
    <DocumentIntelligenceWorkspace
      client={client}
      initialFilePath={demoFiles[0]?.path || ''}
      availableDemoFiles={demoFiles}
    />,
  );
}
