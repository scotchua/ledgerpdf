import { createHash } from 'node:crypto'
import { createReadStream, realpathSync } from 'node:fs'
import path from 'node:path'
import type { BinderFindBatchRequest, BinderFindBatchResult, BinderFindWord, BinderFindWirePage } from '../shared/binder-find'
import { cropFindBox, matchingWords, readTextWindow, rotateFindWord } from '../shared/binder-find'
import { isPageCrop } from '../shared/page-crop'
import { isPathInsideRoot } from '../shared/agent-roots'
import { isImagePath, isSourcePath } from '../shared/source-types'

type EngineReply = { ok: boolean; error?: unknown; text?: unknown }
export type BinderFindDependencies = {
  /** Must reject any path the person has not explicitly opened in this process. */
  authorizePath: (path: string) => string
  runEngine: (command: unknown) => Promise<EngineReply>
  sha256File?: (path: string) => Promise<string>
}

/** Main-process approval state, kept separate from the renderer's requested path. */
export function authorizeBinderFindSource(p: string, grants: {
  allowedInputs: ReadonlySet<string>
  openedInputCanonical: ReadonlyMap<string, string>
  agentSessionCanonical: ReadonlyMap<string, string>
  currentAgentRoots: string[]
}): string {
  const abs = path.resolve(p)
  const humanApproved = grants.openedInputCanonical.get(abs)
  const agentApproved = grants.agentSessionCanonical.get(abs)
  const approved = humanApproved ?? agentApproved
  if (!approved) throw new Error('refused: source was not admitted to this binder')
  // Ordinary read/probe grants keep their existing shape: human opens use the
  // selected path, while authenticated live pushes grant only canonical files.
  if (!grants.allowedInputs.has(humanApproved ? abs : approved)) {
    throw new Error('refused: file not user-authorized this session')
  }
  const current = realpathSync(abs)
  if (current !== approved) throw new Error('refused: opened source path has changed')
  if (!humanApproved && !grants.currentAgentRoots.some((root) => isPathInsideRoot(root, current))) {
    throw new Error('refused: source folder approval was removed')
  }
  if (!isSourcePath(current)) {
    throw new Error('refused: source has no searchable text')
  }
  return current
}

export function sha256BinderFindFile(file: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const hash = createHash('sha256')
    const stream = createReadStream(file)
    stream.on('data', (part) => hash.update(part))
    stream.on('error', reject)
    stream.on('end', () => resolve(hash.digest('hex')))
  })
}

function validRequest(raw: unknown): BinderFindBatchRequest {
  if (!raw || typeof raw !== 'object') throw new Error('refused: invalid binder search request')
  const input = raw as Partial<BinderFindBatchRequest>
  if (typeof input.path !== 'string' || input.path.length < 1 || input.path.length > 4096 ||
      typeof input.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(input.sha256) ||
      typeof input.query !== 'string' || !input.query.trim() || input.query.length > 200 ||
      typeof input.ocr !== 'boolean' || !Number.isInteger(input.limit) || input.limit! < 1 || input.limit! > 200 ||
      !Array.isArray(input.pages) || input.pages.length < 1 || input.pages.length > 16 ||
      (input.offset !== undefined && (!Number.isSafeInteger(input.offset) || input.offset < 0 || input.offset > 200_000))) {
    throw new Error('refused: binder search bounds exceeded')
  }
  for (const page of input.pages) {
    if (!page || typeof page !== 'object' || typeof page.pageId !== 'string' ||
        page.pageId.length < 1 || page.pageId.length > 200 ||
        !Number.isSafeInteger(page.index) || page.index < 0 || page.index > 1_000_000 ||
        !Number.isInteger(page.rotate) || ![0, 90, 180, 270].includes(((page.rotate % 360) + 360) % 360) ||
        (page.crop !== undefined && !isPageCrop(page.crop))) {
      throw new Error('refused: invalid binder search page')
    }
  }
  return input as BinderFindBatchRequest
}

function validWord(raw: BinderFindWord): boolean {
  return raw && typeof raw.t === 'string' &&
    Array.isArray(raw.box) && raw.box.length === 4 &&
    raw.box.every((v) => typeof v === 'number' && Number.isFinite(v)) &&
    raw.box[0] <= raw.box[2] && raw.box[1] <= raw.box[3] &&
    typeof raw.nx === 'number' && Number.isFinite(raw.nx) &&
    typeof raw.ny === 'number' && Number.isFinite(raw.ny)
}

function visibleRect(box: BinderFindWord['box']): BinderFindWord['box'] | null {
  const rect: BinderFindWord['box'] = [
    Math.max(0, box[0]), Math.max(0, box[1]),
    Math.min(1, box[2]), Math.min(1, box[3])
  ]
  return rect[0] < rect[2] && rect[1] < rect[3] ? rect : null
}

/** One authorized source, one bounded engine window, and no full-document probe per page. */
export async function findBinderBatch(raw: unknown, deps: BinderFindDependencies): Promise<BinderFindBatchResult> {
  const request = validRequest(raw)
  const file = deps.authorizePath(request.path)
  const hash = deps.sha256File ?? sha256BinderFindFile
  if ((await hash(file)).toLowerCase() !== request.sha256.toLowerCase()) {
    throw new Error('refused: source file has changed')
  }
  if (!request.ocr && isImagePath(file)) {
    if (deps.authorizePath(request.path) !== file) throw new Error('refused: source authorization changed')
    return { hits: [], skipped: request.pages.length, truncated: 0, capped: false }
  }
  const indices = [...new Set(request.pages.map((page) => page.index))]
  const byIndex = await readTextWindow(indices, request.ocr, async (wanted, withOcr) => {
    const wire = await deps.runEngine({ cmd: 'text', path: file, pages: wanted, words: true, ocr: withOcr })
    if (!wire.ok) throw new Error(`could not search source: ${String(wire.error ?? 'text extraction failed')}`)
    const response = wire.text as { pages?: BinderFindWirePage[] } | undefined
    if (!Array.isArray(response?.pages) || response.pages.length > wanted.length) {
      throw new Error('invalid source text response')
    }
    return response.pages
  })
  if ((await hash(file)).toLowerCase() !== request.sha256.toLowerCase()) {
    throw new Error('refused: source file changed during extraction')
  }
  if (deps.authorizePath(request.path) !== file) {
    throw new Error('refused: source authorization changed during extraction')
  }
  const needle = request.query.trim().replace(/\s+/g, ' ').toLowerCase()
  const hits: BinderFindBatchResult['hits'] = []
  const offset = request.offset ?? 0
  let seen = 0
  let skipped = 0
  let truncated = 0
  let capped = false
  let unlocatable = 0
  const ocrErrors: Array<{ pageId: string; error: string }> = []
  for (const page of request.pages) {
    const got = byIndex.get(page.index)!
    if (got.words_truncated) truncated++
    if (request.ocr && got.ocr_error) ocrErrors.push({ pageId: page.pageId, error: got.ocr_error.slice(0, 500) })
    if (!got.has_text) skipped++
  }
  for (const page of request.pages) {
    const got = byIndex.get(page.index)!
    if (!got.has_text) continue
    if (!Array.isArray(got.words) || typeof got.text !== 'string') throw new Error('invalid source words response')
    // Never drop a word before phrase matching: that would join neighbors that
    // were separated by text outside the CropBox and manufacture a phrase.
    if (!got.words.every(validWord)) throw new Error('invalid source word geometry')
    const words = got.words.map((word) => rotateFindWord(word, page.rotate))
    const matched = matchingWords(words, got.text, needle, page.rotate % 180 !== 0)
    for (const word of matched) {
      const rect = visibleRect(cropFindBox(word.box, page))
      if (!rect) { unlocatable++; continue }
      if (seen++ < offset) continue
      if (hits.length >= request.limit) { capped = true; continue }
      hits.push({
        pageId: page.pageId,
        text: word.t.slice(0, 256),
        row: (word.row || word.t).slice(0, 512),
        rect,
        source: got.source === 'ocr' || got.source === 'unverified' ? got.source : 'native',
        ...(got.source === 'ocr' && typeof word.conf === 'number' && Number.isFinite(word.conf)
          ? { confidence: Math.max(0, Math.min(100, word.conf)) } : {})
      })
    }
  }
  return { hits, skipped, truncated, capped,
    ...(ocrErrors.length ? { ocrErrors } : {}),
    ...(unlocatable ? { unlocatable } : {}) }
}
