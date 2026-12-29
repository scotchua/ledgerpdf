/**
 * The one committed-quit cleanup. Binder working copies and leases, and the
 * temporary print files, are all released inside a single bounded wait on
 * `will-quit`.
 *
 * `will-quit`, not `before-quit`: Electron fires `before-quit` BEFORE it asks
 * each window to close, so a cleanup there ran before the unsaved-changes
 * prompt and still ran when the person chose "Keep editing". `will-quit` fires
 * only once every window has closed and the quit is committed, so a quit the
 * person cancels never reaches this handler and nothing is cleaned.
 *
 * Nothing else may hook `app.quit` for cleanup: a second hook would compete
 * with this wait and let the process exit before the deletes landed.
 */

export const QUIT_CLEANUP_TIMEOUT_MS = 3000
/** A save the person asked for gets to finish. The engine gives up on one after five minutes. */
export const QUIT_SAVE_TIMEOUT_MS = 6 * 60_000

export interface QuitEventLike {
  preventDefault(): void
}

export interface QuitAppLike {
  quit(): void
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  on(event: string, listener: (...args: any[]) => void): unknown
}

export interface QuitCleanupDeps {
  /** Binders with a working copy or lease still held. Read when the quit commits. */
  openBinders: () => Iterable<string>
  releaseBinder: (binder: string) => Promise<unknown>
  /** Start the app again after this quit, because the person asked for it meanwhile. */
  startAgain?: (file: string | undefined) => void
  /** Files still being written. The quit waits for them before its short cleanup wait starts. */
  savesInProgress?: () => Promise<unknown>[]
  /** True when a temporary print file (spool or private copy) is still tracked. */
  hasPrintWork: () => boolean
  /** Removes print files that are no longer in use. Must never touch one still in use. */
  cleanupPrint: () => Promise<unknown>
  /** Longest wait for the cleanup, once nothing is being written. */
  timeoutMs?: number
  /** Longest wait for files still being written. */
  saveTimeoutMs?: number
}

export interface QuitCleanupHandler {
  (event: QuitEventLike): void
  /**
   * Call before opening a window or a file. True means the quit is already
   * committed, so open nothing: work started now would be cut off. The app
   * starts again, with that file, once the quit is done.
   */
  reopenLater: (file?: string) => boolean
}

/** Runs `work`, turning a synchronous throw or a rejection into a settled promise. */
const settle = (work: () => Promise<unknown>): Promise<void> =>
  Promise.resolve()
    .then(work)
    .then(
      () => undefined,
      () => undefined
    )

/**
 * The `will-quit` listener. With nothing pending it does not touch the quit.
 * Otherwise it holds the quit once, lets files being written finish, runs every
 * cleanup concurrently under one deadline, then asks to quit again. A later
 * `will-quit` (for example the one that follows the quit request below) passes
 * straight through.
 */
export function createQuitCleanupHandler(
  app: Pick<QuitAppLike, 'quit'>,
  deps: QuitCleanupDeps
): QuitCleanupHandler {
  const timeoutMs = deps.timeoutMs ?? QUIT_CLEANUP_TIMEOUT_MS
  const saveTimeoutMs = deps.saveTimeoutMs ?? QUIT_SAVE_TIMEOUT_MS
  const within = (work: Promise<unknown>, ms: number): Promise<void> => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const deadline = new Promise<void>((resolve) => { timer = setTimeout(resolve, ms) })
    return Promise.race([work.then(() => undefined), deadline]).finally(() => clearTimeout(timer))
  }
  let done = false
  let running = false
  let reopen = false
  let reopenWith: string | undefined
  const handler = (event: QuitEventLike): void => {
    if (done) return
    if (running) {
      // A second quit request while the one wait is open: keep waiting, never start a second cleanup.
      event.preventDefault()
      return
    }
    let binders: string[] = []
    let printPending = false
    let saves: Promise<unknown>[] = []
    try {
      binders = [...deps.openBinders()]
      saves = deps.savesInProgress?.() ?? []
      printPending = deps.hasPrintWork()
    } catch {
      // An unreadable state must not trap the person in an app that will not quit.
      return
    }
    if (binders.length === 0 && !printPending && saves.length === 0) return
    running = true
    // Hold the quit just long enough for the deletes to land; a sibling or a
    // print file left behind by a slow disk is what this handler exists to prevent.
    event.preventDefault()
    const work = Promise.all([
      ...binders.map((binder) => settle(() => deps.releaseBinder(binder))),
      printPending ? settle(() => deps.cleanupPrint()) : Promise.resolve()
    ])
    const written = saves.length ? within(Promise.all(saves.map((save) => settle(() => save))), saveTimeoutMs) : undefined
    void (written ? written.then(() => within(work, timeoutMs)) : within(work, timeoutMs)).then(() => {
      done = true
      running = false
      if (reopen) deps.startAgain?.(reopenWith)
      app.quit()
    })
  }
  return Object.assign(handler, {
    reopenLater: (file?: string): boolean => {
      if (running) {
        reopen = true
        reopenWith = file ?? reopenWith
      }
      return running || done
    }
  })
}

/** Registers the one committed-quit cleanup on the app. Returns the listener so tests can detach it. */
export function registerQuitCleanup(app: QuitAppLike, deps: QuitCleanupDeps): QuitCleanupHandler {
  const handler = createQuitCleanupHandler(app, deps)
  app.on('will-quit', handler)
  return handler
}
