import { createHash, randomUUID } from 'node:crypto'
import { copyFile, lstat, mkdir, readdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { constants, createReadStream, existsSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { documentFileName } from '../shared/document-edit'

/** What one run of the app wrote down about a private file, so the next run knows whether to keep it. */
interface Entry {
  /** The autosave that needs this file, if one named it. */
  recovery?: string
  /** The bytes this app wrote. Missing when it stopped before the file was finished. */
  sha256?: string
  /** The file the person opened that this one was made from. */
  origin?: string
}

const SHA256 = /^[0-9a-f]{64}$/
/** What a stopped write leaves in the app's folder: the engine's copy of a PDF, or an autosave's. */
const UNFINISHED = /^(?:\.ledgerpdf-edit-[a-z0-9_]{8}|\.\.[0-9a-f]{64}\.wpt-recovery\.json\.\d+\.[0-9a-f-]{36}\.tmp)$/
/** The names `create` makes. */
const LISTED = /^\..+\.[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.wpt-working\.pdf$/s
/** The names `scratch` makes. */
const SCRATCH = /^scratch-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/

/** The part of a private file's name a person would know, in characters and a length that every drive keeps as given. */
function privateStem(name: string): string {
  const clean = name.replace(/[\p{Cc}\p{Zl}\p{Zp}\p{Cs}]/gu, ' ').replace(/^[.\s]+/, '')
  let stem = ''
  for (const character of clean) {
    if (stem.length + character.length > 80 || Buffer.byteLength(stem + character) > 160) break
    stem += character
  }
  return stem.trim() || 'document'
}

export const DESTINATION_ORIGINAL =
  'This document was made from that file, so it was not changed. Choose a different name. To replace a PDF you just opened, use Save over original.'
export const DESTINATION_UNREADABLE =
  'LedgerPDF could not check the file that already has this name, so it did not replace it. Choose a different name.'

async function strictSha256(file: string): Promise<string> {
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(file)) hash.update(chunk as Buffer)
  return hash.digest('hex')
}

async function sha256(file: string): Promise<string | undefined> {
  try {
    return await strictSha256(file)
  } catch {
    return undefined
  }
}

/**
 * Refuse a destination whose bytes match a known original of this document, or
 * that exists and cannot be read so its bytes cannot be checked. A destination
 * that does not exist is allowed.
 */
export async function assertNotOriginalHash(
  output: string,
  knownSha256s: readonly string[],
  readFileHash: (file: string) => Promise<string> = strictSha256
): Promise<void> {
  if (!knownSha256s.length) return
  let digest: string
  try {
    digest = await readFileHash(output)
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') {
      try {
        await lstat(output)
      } catch (lstatError) {
        if ((lstatError as NodeJS.ErrnoException)?.code === 'ENOENT') return
      }
    }
    throw new Error(DESTINATION_UNREADABLE)
  }
  const lower = digest.toLowerCase()
  if (knownSha256s.some((hash) => hash.toLowerCase() === lower)) throw new Error(DESTINATION_ORIGINAL)
}

/** Whether this is a file itself, not a link to one somewhere else. */
async function isPlainFile(file: string): Promise<boolean> {
  try { return (await lstat(file)).isFile() } catch { return false }
}

async function isPlainFolder(file: string): Promise<boolean> {
  try { return (await lstat(file)).isDirectory() } catch { return false }
}

/**
 * The private files the open document is made of once it has been edited.
 *
 * They hold client pages, so none may outlive the document. A file stays while
 * the open document or its undo history uses it, or while an autosave names it.
 * Everything else is deleted, at the next start if a crash prevented it.
 *
 * They all live in one folder that belongs to the app, and nothing outside that
 * folder is ever deleted or offered back. The list beside them says what each
 * one is for. It is an ordinary file that could be damaged or changed, so it
 * never decides by itself what belongs to LedgerPDF.
 */
export class DocumentEdits {
  private readonly entries = new Map<string, Entry>()
  /** Files in the folder that are no longer the ones this app wrote there. They are left alone. */
  private readonly replaced = new Set<string>()
  /** Files the open document or its undo history may still read. */
  private inUse = new Set<string>()
  /** Those the window has said it reads. A new one is not in the document until then. */
  private shown = new Set<string>()
  /** Files the engine has not finished. Deleting one now would only let it come back. */
  private readonly writing = new Set<string>()
  /** Working folders of engine runs that are still there. */
  private readonly scratches = new Set<string>()
  /** True once a committed quit has started cleaning up private files. */
  private quitting = false
  /** The open document has work that no save or autosave holds. */
  private unsaved: string | undefined
  private ledger: Promise<unknown> = Promise.resolve()
  private cleaning: Promise<unknown> = Promise.resolve()

  constructor(private readonly options: {
    /** Where the list of private files is kept. */
    ledger: () => string
    /** The app's own folder for them. */
    dir: () => string
    /** Resolves once nothing that began earlier can still be reading these files. */
    settled?: () => Promise<unknown>
    /** Ask running edit or OCR writers to stop on a committed quit. */
    stopWriters?: () => Promise<unknown>
  }) {}

  /** Whether this file belongs to the open document. Takes a native canonical path. */
  owns(file: string): boolean {
    return this.entries.has(path.resolve(file))
  }

  /** Whether anything is left that has to be cleaned up before the app may quit. */
  pending(): boolean {
    return this.unsaved !== undefined || this.scratches.size > 0 || [...this.entries.keys()].some((file) => !this.replaced.has(file))
  }

  /** The folder, made if it is missing. A link in its place would lead somewhere the app does not own. */
  private async home(): Promise<string> {
    const dir = this.options.dir()
    await mkdir(dir, { recursive: true, mode: 0o700 })
    if (!(await lstat(dir)).isDirectory()) throw new Error('LedgerPDF could not use its folder for edited pages.')
    return realpathSync.native(dir)
  }

  private async write(): Promise<void> {
    const file = this.options.ledger()
    const text = JSON.stringify({ files: Object.fromEntries(this.entries), ...(this.unsaved ? { unsaved: this.unsaved } : {}) })
    const work = this.ledger.then(async () => {
      await mkdir(path.dirname(file), { recursive: true })
      const next = `${file}.next`
      await writeFile(next, text, { encoding: 'utf8', mode: 0o600 })
      await rename(next, file)
    })
    this.ledger = work.catch(() => {})
    return work
  }

  private async read(home: string): Promise<{ files: Map<string, Entry>; unsaved?: string }> {
    const files = new Map<string, Entry>()
    try {
      const raw = JSON.parse(await readFile(this.options.ledger(), 'utf8')) as { files?: Record<string, Entry>; unsaved?: unknown }
      for (const [file, entry] of Object.entries(raw.files ?? {})) {
        if (path.dirname(file) !== home || !LISTED.test(path.basename(file))) continue
        files.set(file, {
          ...(typeof entry?.recovery === 'string' ? { recovery: entry.recovery } : {}),
          ...(typeof entry?.sha256 === 'string' && SHA256.test(entry.sha256) ? { sha256: entry.sha256 } : {}),
          ...(typeof entry?.origin === 'string' ? { origin: entry.origin } : {})
        })
      }
      return { files, ...(typeof raw.unsaved === 'string' && raw.unsaved ? { unsaved: raw.unsaved } : {}) }
    } catch {
      return { files } // no list yet, or an unreadable one
    }
  }

  /** A new name for a private file made from `near`, listed before it exists. */
  async create(near: string): Promise<string> {
    if (this.quitting) throw new Error('LedgerPDF is closing.')
    const name = documentFileName(near)
    const stem = privateStem(path.basename(name, path.extname(name)))
    const target = path.join(await this.home(), `.${stem}.${randomUUID()}.wpt-working.pdf`)
    if (this.quitting) throw new Error('LedgerPDF is closing.')
    const from = path.resolve(near)
    this.entries.set(target, { origin: this.entries.get(from)?.origin ?? from })
    this.inUse.add(target)
    this.writing.add(target)
    try {
      await this.write()
    } catch (error) {
      // Nothing was made, so there is nothing to clean up later.
      this.entries.delete(target)
      this.inUse.delete(target)
      this.writing.delete(target)
      throw error
    }
    return target
  }

  /**
   * A folder for what one engine run writes while it works, such as the picture
   * of a page being read. A run that is stopped by force cannot tidy up after
   * itself, so the app deletes the folder, now or at the next start.
   */
  async scratch(): Promise<string> {
    if (this.quitting) throw new Error('LedgerPDF is closing.')
    const dir = path.join(await this.home(), `scratch-${randomUUID()}`)
    await mkdir(dir, { mode: 0o700 })
    this.scratches.add(dir)
    return dir
  }

  /** Delete such a folder. A program that was just stopped may hold a file in it a moment longer. */
  async dropScratch(dir: string): Promise<void> {
    if (!SCRATCH.test(path.basename(dir))) return
    if (!(await isPlainFolder(dir))) {
      this.scratches.delete(dir)
      return
    }
    await rm(dir, { recursive: true, force: true, maxRetries: 4, retryDelay: 50 })
      .then(() => this.scratches.delete(dir), () => {})
  }

  /** Call once the engine has written the file. */
  async written(file: string): Promise<void> {
    const target = path.resolve(file)
    if (this.quitting) {
      this.inUse.delete(target)
      this.writing.delete(target)
      await this.prune()
      return
    }
    const bytes = await sha256(target)
    const entry = this.entries.get(target)
    if (entry && bytes) {
      this.entries.set(target, { ...entry, sha256: bytes })
      await this.write()
    }
    this.writing.delete(target)
    // The document may have been closed in the meantime.
    if (!this.inUse.has(target)) await this.prune()
  }

  /** The file a person opened that this one was made from. It stays the same however often the pages are changed. */
  originOf(file: string): string {
    const target = path.resolve(file)
    return this.entries.get(target)?.origin ?? target
  }

  /** Each private file of the open document and its undo history, with the file a person opened that it was made from. */
  openEdits(): Array<{ path: string; origin: string }> {
    return [...this.entries].flatMap(([file, { origin }]) => origin && this.inUse.has(file) ? [{ path: file, origin }] : [])
  }

  /** The open document has work nothing on disk holds yet, or no longer does. A crash now is reported at the next start. */
  async noteUnsaved(name: string | undefined): Promise<void> {
    if (this.unsaved === name) return
    this.unsaved = name
    await this.write()
  }

  /** Copy a file the document was opened from, so it can be replaced on disk. */
  async snapshot(original: string, expectedSha256: string): Promise<string | undefined> {
    const target = await this.create(original)
    try {
      await copyFile(original, target, constants.COPYFILE_EXCL)
      if (await sha256(target) === expectedSha256) {
        await this.written(target)
        return target
      }
    } catch { /* discarded below */ }
    await this.discard([target])
    return undefined
  }

  /** Delete files that never became part of the document. */
  async discard(files: readonly string[]): Promise<void> {
    for (const file of files) {
      this.inUse.delete(path.resolve(file))
      this.writing.delete(path.resolve(file))
    }
    await this.prune()
  }

  /** Versions the window was given and did not put into the document. One the document reads is never touched. */
  async notUsed(files: readonly string[]): Promise<void> {
    const unused = files.map((file) => path.resolve(file)).filter((file) => this.entries.has(file) && !this.shown.has(file))
    if (unused.length) await this.discard(unused)
  }

  /** An undo step was given up, so the document may no longer read a file it did. `files` are all it still reads. */
  async stillUsed(files: readonly string[]): Promise<void> {
    const now = new Set(files.map((file) => path.resolve(file)).filter((file) => this.entries.has(file)))
    const gone = [...this.shown].filter((file) => !now.has(file))
    this.shown = now
    if (!gone.length) return
    for (const file of gone) this.inUse.delete(file)
    await this.prune()
  }

  /** Another document took over, or none did. Only `files` are still in use. */
  async keepOnly(files: readonly string[]): Promise<void> {
    this.inUse = new Set(files.map((file) => path.resolve(file)).filter((file) => this.entries.has(file)))
    this.shown = new Set(this.inUse)
    await this.noteUnsaved(undefined).catch(() => {})
    await this.prune()
  }

  /**
   * Committed quit: ask any running edit or OCR writers to stop, release files
   * still marked as being written, and delete every unused private file before
   * the process exits. Never call on a cancelled quit or a normal close.
   */
  async quitCleanup(): Promise<void> {
    this.quitting = true
    await Promise.resolve(this.options.stopWriters?.()).catch(() => {})
    await Promise.all([...this.scratches].map((dir) => this.dropScratch(dir)))
    this.writing.clear()
    await this.keepOnly([])
  }

  /**
   * An autosave names these files, so a crash must leave them in place. Call it
   * with `replacing` before the autosave is written, since the one on disk still
   * needs its own files until then, and without it afterwards.
   */
  async recoveryNames(recovery: string, files: readonly string[], replacing = false): Promise<void> {
    const named = new Set(files.map((file) => path.resolve(file)))
    let changed = false
    for (const [file, entry] of this.entries) {
      if (named.has(file)) {
        if (entry.recovery === recovery) continue
        this.entries.set(file, { ...entry, recovery })
      } else {
        if (replacing || entry.recovery !== recovery) continue
        const { recovery: _gone, ...rest } = entry
        this.entries.set(file, rest)
      }
      changed = true
    }
    if (!changed) return
    await this.write()
    // The autosave may have been the last thing that needed a file.
    if (!replacing) void this.prune()
  }

  /** The autosave is gone. */
  async recoveryRemoved(recovery: string): Promise<void> {
    await this.recoveryNames(recovery, [])
    await this.prune()
  }

  /**
   * The files an autosave needs that are still exactly what this app wrote. The
   * autosave only asks: the file has to be in the app's own folder, listed for
   * this autosave, and hold the bytes that both of them recorded.
   */
  async available(recovery: string, sources: unknown): Promise<string[]> {
    const out: string[] = []
    for (const source of Array.isArray(sources) ? sources : []) {
      const { path: file, fingerprint } = (source ?? {}) as { path?: unknown; fingerprint?: { sha256?: unknown } }
      const expected = fingerprint?.sha256
      if (typeof file !== 'string' || typeof expected !== 'string' || !SHA256.test(expected)) continue
      const target = path.resolve(file)
      const entry = this.entries.get(target)
      if (entry?.recovery === recovery && entry.sha256 === expected && await isPlainFile(target) &&
        await sha256(target) === expected) out.push(target)
    }
    return out
  }

  /**
   * At start, before anything opens: delete what a crash left behind. Returns the
   * name of a document whose last changes no save or autosave holds, so it can
   * be reported once.
   */
  async startUp(): Promise<string | undefined> {
    let lost: string | undefined
    try {
      const home = await this.home()
      const listed = await this.read(home)
      lost = listed.unsaved
      // The folder is the app's, so a file with one of its names is too, listed or not.
      for (const name of await readdir(home)) {
        const file = path.join(home, name)
        if (SCRATCH.test(name)) await this.dropScratch(file)
        if (UNFINISHED.test(name) && await isPlainFile(file)) await rm(file, { force: true }).catch(() => {})
        if (!LISTED.test(name) || this.entries.has(file)) continue
        const { recovery, ...rest } = listed.files.get(file) ?? {}
        // An autosave still waiting to be offered keeps its files.
        this.entries.set(file, { ...rest, ...(recovery && existsSync(recovery) ? { recovery } : {}) })
      }
      await this.write()
    } catch { /* the folder cannot be used now: edits will say so, and the next start tries again */ }
    await this.prune()
    return lost
  }

  private prune(): Promise<void> {
    const work = this.cleaning.then(async () => {
      const unused = (): string[] => [...this.entries].filter(([file, entry]) =>
        !entry.recovery && !this.inUse.has(file) && !this.writing.has(file) && !this.replaced.has(file)).map(([file]) => file)
      if (!unused().length) return
      await this.options.settled?.()
      let changed = false
      for (const file of unused()) {
        try {
          const wrote = this.entries.get(file)?.sha256
          if (existsSync(file) && (!await isPlainFile(file) || (wrote && await sha256(file) !== wrote))) {
            // Something else took its place since. It stays, and stays listed so that the next start knows too.
            this.replaced.add(file)
            continue
          }
          await rm(file, { force: true })
          this.entries.delete(file)
          changed = true
        } catch { /* still open somewhere: the list keeps it for the next start */ }
      }
      if (changed) await this.write()
    }).catch(() => {})
    this.cleaning = work
    return work
  }
}
