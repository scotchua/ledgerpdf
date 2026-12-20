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
  /** True when a temporary print file (spool or private copy) is still tracked. */
  hasPrintWork: () => boolean
  /** Removes print files that are no longer in use. Must never touch one still in use. */
  cleanupPrint: () => Promise<unknown>
  /** Longest total wait for all of the above. */
  timeoutMs?: number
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
 * Otherwise it holds the quit once, runs every cleanup concurrently under one
 * deadline, then asks to quit again. A later `will-quit` (for example the one
 * that follows the quit request below) passes straight through.
 */
export function createQuitCleanupHandler(
  app: Pick<QuitAppLike, 'quit'>,
  deps: QuitCleanupDeps
): (event: QuitEventLike) => void {
  const timeoutMs = deps.timeoutMs ?? QUIT_CLEANUP_TIMEOUT_MS
  let done = false
  let running = false
  return (event) => {
    if (done) return
    if (running) {
      // A second quit request while the one wait is open: keep waiting, never start a second cleanup.
      event.preventDefault()
      return
    }
    let binders: string[] = []
    let printPending = false
    try {
      binders = [...deps.openBinders()]
      printPending = deps.hasPrintWork()
    } catch {
      // An unreadable state must not trap the person in an app that will not quit.
      return
    }
    if (binders.length === 0 && !printPending) return
    running = true
    // Hold the quit just long enough for the deletes to land; a sibling or a
    // print file left behind by a slow disk is what this handler exists to prevent.
    event.preventDefault()
    const work = Promise.all([
      ...binders.map((binder) => settle(() => deps.releaseBinder(binder))),
      printPending ? settle(() => deps.cleanupPrint()) : Promise.resolve()
    ])
    let timer: ReturnType<typeof setTimeout> | undefined
    const deadline = new Promise<void>((resolve) => {
      timer = setTimeout(resolve, timeoutMs)
    })
    void Promise.race([work, deadline]).then(() => {
      if (timer) clearTimeout(timer)
      done = true
      running = false
      app.quit()
    })
  }
}

/** Registers the one committed-quit cleanup on the app. Returns the listener so tests can detach it. */
export function registerQuitCleanup(app: QuitAppLike, deps: QuitCleanupDeps): (event: QuitEventLike) => void {
  const handler = createQuitCleanupHandler(app, deps)
  app.on('will-quit', handler)
  return handler
}
