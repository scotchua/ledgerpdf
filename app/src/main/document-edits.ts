import { createHash, randomUUID } from 'node:crypto'
import { copyFile, mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { constants, createReadStream, existsSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { documentFileName, isPrivateDocumentFile } from '../shared/document-edit'

/** What one run of the app wrote down about a private file, so the next run can clean up after a crash. */
interface Entry {
  /** The autosave that needs this file, if one named it. */
  recovery?: string
}

const SHA256 = /^[0-9a-f]{64}$/

async function sha256(file: string): Promise<string | undefined> {
  try {
    const hash = createHash('sha256')
    for await (const chunk of createReadStream(file)) hash.update(chunk as Buffer)
    return hash.digest('hex')
  } catch {
    return undefined
  }
}

/**
 * The private files the open document is made of once it has been edited.
 *
 * They hold client pages, so none may outlive the document. A file stays while
 * the open document or its undo history uses it, or while an autosave names it.
 * Everything else is deleted. A list on disk names them all, because a crash
 * gives this run no chance to delete anything: the next start does it.
 */
export class DocumentEdits {
  private readonly entries = new Map<string, Entry>()
  /** Files the open document or its undo history may still read. */
  private inUse = new Set<string>()
  /** Files the engine has not finished. Deleting one now would only let it come back. */
  private readonly writing = new Set<string>()
  private ledger: Promise<unknown> = Promise.resolve()
  private cleaning: Promise<unknown> = Promise.resolve()

  constructor(private readonly options: {
    /** Where the list of private files is kept. */
    ledger: () => string
    /** Used when a document's own folder cannot be written to. */
    fallbackDir: () => string
    /** Resolves once nothing that began earlier can still be reading these files. */
    settled?: () => Promise<unknown>
    hide?: (file: string) => Promise<void>
  }) {}

  /** Whether this file belongs to the open document. Takes a native canonical path. */
  owns(file: string): boolean {
    return this.entries.has(path.resolve(file))
  }

  /** Whether anything is left that has to be deleted before the app may quit. */
  pending(): boolean {
    return this.entries.size > 0
  }

  private async write(): Promise<void> {
    const file = this.options.ledger()
    const text = JSON.stringify({ files: Object.fromEntries(this.entries) })
    const work = this.ledger.then(async () => {
      await mkdir(path.dirname(file), { recursive: true })
      const next = `${file}.next`
      await writeFile(next, text, { encoding: 'utf8', mode: 0o600 })
      await rename(next, file)
    })
    this.ledger = work.catch(() => {})
    return work
  }

  private async read(): Promise<Map<string, Entry>> {
    const out = new Map<string, Entry>()
    try {
      const raw = JSON.parse(await readFile(this.options.ledger(), 'utf8')) as { files?: Record<string, Entry> }
      for (const [file, entry] of Object.entries(raw.files ?? {})) {
        // Only ever a name this class makes. The list must not become a way to delete anything else.
        if (path.isAbsolute(file) && isPrivateDocumentFile(file)) {
          out.set(path.resolve(file), typeof entry?.recovery === 'string' ? { recovery: entry.recovery } : {})
        }
      }
    } catch { /* no list yet, or an unreadable one: there is nothing this run may delete */ }
    return out
  }

  /**
   * A new name for a private file beside `near`, listed before it exists. The
   * document's own folder is used so that an agent approved for the folder can
   * read the open document, the same as a binder's working copy.
   */
  async create(near: string, name = documentFileName(near)): Promise<string> {
    const stem = path.basename(name, path.extname(name)).replace(/^\.+/, '').slice(0, 80) || 'document'
    const file = `.${stem}.${randomUUID()}.wpt-working.pdf`
    let dir = path.dirname(path.resolve(near))
    try {
      dir = realpathSync.native(dir)
      const probe = path.join(dir, `.${randomUUID()}.wpt-write-test`)
      await writeFile(probe, '', { flag: 'wx' })
      await rm(probe, { force: true })
    } catch {
      await mkdir(this.options.fallbackDir(), { recursive: true, mode: 0o700 })
      dir = realpathSync.native(this.options.fallbackDir())
    }
    const target = path.join(dir, file)
    this.entries.set(target, {})
    this.inUse.add(target)
    this.writing.add(target)
    await this.write()
    return target
  }

  /** Call once the engine has written the file. */
  async written(file: string): Promise<void> {
    await this.options.hide?.(file)
    this.writing.delete(path.resolve(file))
    // The document may have been closed in the meantime.
    if (!this.inUse.has(path.resolve(file))) await this.prune()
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

  /** Another document took over, or none did. Only `files` are still in use. */
  async keepOnly(files: readonly string[]): Promise<void> {
    this.inUse = new Set(files.map((file) => path.resolve(file)).filter((file) => this.entries.has(file)))
    await this.prune()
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
      if (named.has(file) === (entry.recovery === recovery) || (replacing && !named.has(file))) continue
      this.entries.set(file, named.has(file) ? { recovery } : {})
      changed = true
    }
    if (changed) await this.write()
  }

  /** The autosave is gone. */
  async recoveryRemoved(recovery: string): Promise<void> {
    await this.recoveryNames(recovery, [])
    await this.prune()
  }

  /**
   * The files an autosave needs that are still exactly what it recorded. Only a
   * file this installation listed counts, never one the autosave merely names.
   */
  async available(recovery: string, sources: unknown): Promise<string[]> {
    const out: string[] = []
    for (const source of Array.isArray(sources) ? sources : []) {
      const { path: file, fingerprint } = (source ?? {}) as { path?: unknown; fingerprint?: { sha256?: unknown } }
      const expected = fingerprint?.sha256
      if (typeof file !== 'string' || typeof expected !== 'string' || !SHA256.test(expected)) continue
      const target = path.resolve(file)
      if (this.entries.get(target)?.recovery === recovery && await sha256(target) === expected) out.push(target)
    }
    return out
  }

  /** At start, before anything opens: delete what a crash left behind. */
  async startUp(): Promise<void> {
    for (const [file, entry] of await this.read()) if (!this.entries.has(file)) this.entries.set(file, entry)
    // An autosave still waiting to be offered keeps its files.
    for (const [file, entry] of this.entries) {
      if (entry.recovery && !existsSync(entry.recovery)) this.entries.set(file, {})
    }
    await this.prune()
  }

  private prune(): Promise<void> {
    const work = this.cleaning.then(async () => {
      const unused = (): string[] => [...this.entries]
        .filter(([file, entry]) => !entry.recovery && !this.inUse.has(file) && !this.writing.has(file)).map(([file]) => file)
      if (!unused().length) return
      await this.options.settled?.()
      let changed = false
      for (const file of unused()) {
        try {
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
