/** Share thumbnail slots across the rail. A page leaving the visible window
 * gives up its queued work immediately. Non-interruptible reads already in
 * progress keep their slot until they settle or their document is retired. */
type Draw = (signal: AbortSignal) => Promise<string>
interface Request {
  source: string
  retire: () => void
  start: () => Promise<void>
}

export class ThumbnailRenderer {
  private readonly active = new Set<Request>()
  private readonly queued = new Set<Request>()
  private readonly images = new Map<string, { source: string; url: string }>()
  private characters = 0

  constructor(private readonly concurrency = 3, private readonly imageLimit = 96,
    private readonly characterLimit = 8 * 1024 * 1024) {}

  request(source: string, key: string, signal: AbortSignal, draw: Draw): Promise<string> {
    signal.throwIfAborted()
    const hit = this.images.get(key)
    if (hit) {
      this.images.delete(key)
      this.images.set(key, hit)
      return Promise.resolve(hit.url)
    }
    const controller = new AbortController()
    const combined = AbortSignal.any([signal, controller.signal])
    return new Promise((resolve, reject) => {
      const request: Request = {
        source,
        retire: () => {
          controller.abort()
          // PDF.js can discard an unanswered getPage message on worker
          // teardown. A retired document cannot reserve a slot in the new one.
          this.active.delete(request)
          reject(controller.signal.reason)
        },
        start: async () => {
          this.active.add(request)
          try {
            // Let the current source invalidation finish clearing PDF caches
            // before a newly available slot asks for a document.
            await Promise.resolve()
            combined.throwIfAborted()
            const url = await draw(combined)
            combined.throwIfAborted()
            this.remember(key, source, url)
            resolve(url)
          } catch (error) {
            reject(error)
          } finally {
            combined.removeEventListener('abort', cancelQueued)
            this.active.delete(request)
            this.pump()
          }
        }
      }
      const cancelQueued = (): void => {
        if (this.queued.delete(request)) reject(combined.reason)
      }
      combined.addEventListener('abort', cancelQueued, { once: true })
      this.queued.add(request)
      this.pump()
    })
  }

  forget(source: string): void {
    for (const request of [...this.active, ...this.queued])
      if (request.source === source) request.retire()
    for (const [key, image] of this.images)
      if (image.source === source) this.evict(key)
    this.pump()
  }

  private pump(): void {
    for (const request of this.queued) {
      if (this.active.size >= this.concurrency) break
      this.queued.delete(request)
      void request.start()
    }
  }

  private evict(key: string): void {
    const image = this.images.get(key)
    if (image) {
      this.characters -= image.url.length
      this.images.delete(key)
    }
  }

  private remember(key: string, source: string, url: string): void {
    this.evict(key)
    if (url.length > this.characterLimit) return
    this.images.set(key, { source, url })
    this.characters += url.length
    while (this.images.size > this.imageLimit || this.characters > this.characterLimit)
      this.evict(this.images.keys().next().value!)
  }
}
