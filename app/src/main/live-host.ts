/**
 * Live agent access: a local socket that lets the MCP server work on the
 * binder the app has open, instead of a private copy.
 *
 * WHY A SOCKET AND NOT HTTP. MCP already works over stdio and is fully tested
 * there, so there is nothing to gain by moving the protocol. Only the session
 * state needs to cross. That makes this channel two verbs — pull and push —
 * rather than an endpoint that speaks arbitrary MCP, which is both far less to
 * get wrong and far less to attack.
 *
 * SECURITY. This opens a listening endpoint in an app that holds client tax
 * documents, so it is deliberately narrow:
 *
 *  - OFF unless the user turns it on. Same default-deny posture as the approved
 *    folders list; an app that is merely running is not reachable.
 *  - A unix socket (POSIX) or named pipe (Windows) — never a TCP port, so
 *    there is no network surface at all, not even loopback.
 *  - On POSIX the socket file is chmod 0600. On Windows the randomized named
 *    pipe is explicitly not made readable/writable to all accounts; the token
 *    remains the cross-platform authentication boundary.
 *  - A per-launch 32-byte token must be the first line a client sends. The
 *    endpoint file carrying it is 0600 on POSIX and lives beneath the user's
 *    profile ACL on Windows.
 *  - Three verbs only: pull, push and withdraw. A client that authenticates can
 *    read the working binder, offer a replacement and take its own offer back.
 *    It cannot reach the filesystem, the "ask me first" setting or an approval
 *    through this channel. Those are window-only IPC in main/index.ts.
 *
 * Nothing here reaches the network outbound; the product's local-only claim is
 * unchanged.
 */

import { createServer, type Server as NetServer, type Socket } from 'node:net'
import { randomBytes, timingSafeEqual } from 'node:crypto'
import { chmod, writeFile, rm, mkdir } from 'node:fs/promises'
import path from 'node:path'
import { liveDir, liveEndpointFile } from '../shared/live-endpoint'
import { plainText, type AgentWriteMode } from '../shared/live-approval'

export interface LiveHandle {
  socketPath: string
  token: string
  endpointFile: string
}

export interface LiveHooks {
  pull: () => Promise<{
    session: unknown
    path: string | null
    documentId?: string
    currentPage?: string | null
    revision?: number
    /** Whether changes apply at once or wait for a person. For an agent to know, never to set. */
    writeMode?: AgentWriteMode
    /** Edited pages are in the app's own folder. An agent may read one only if it may read the file it was made from. */
    openEdits?: Array<{ path: string; origin: string }>
  }>
  push: (
    session: unknown,
    focus: string | null,
    expectedRevision: number | undefined,
    from: LivePushContext
  ) => Promise<void>
  /** The client on this connection stopped waiting, or its socket closed. A host that never holds a change needs neither this nor `stopping`. */
  withdraw?: (connection: number) => void
  /** Live access is ending. Called while replies can still be delivered. */
  stopping?: () => void
}

export interface LivePushContext {
  /** The app's own number for the socket. A client cannot choose or borrow one. */
  connection: number
  /** The name the MCP client gave, fixed by the first push on the connection. */
  agent: string
  /** The client understands a "waiting for approval" reply. */
  canWait: boolean
  /** Tell the client the change is held, and for how long at most. */
  waiting: (expiresInMs: number) => void
  /** False once the client has gone or live access ended. Nobody is left to hold a change for. */
  connected: () => boolean
}

let server: NetServer | null = null
let handle: LiveHandle | null = null
let activeHooks: LiveHooks | null = null
let connections = 0
const open = new Set<Socket>()
const MAX_MESSAGE_BYTES = 32 * 1024 * 1024

export function liveStatus(): LiveHandle | null {
  return handle
}

/**
 * Windows has no filesystem socket; a named pipe is the equivalent.
 *
 * The prefix stays `workpaper-binder` through the LedgerPDF rename, matching
 * live-endpoint.ts. Nothing discovers the pipe by name — the endpoint file
 * carries the exact path — so this is only an identifier, and keeping the pair
 * in step is worth more than making it read prettily.
 */
function socketPathFor(dir: string): string {
  if (process.platform === 'win32') {
    return path.join('\\\\.\\pipe', `workpaper-binder-${randomBytes(8).toString('hex')}`)
  }
  return path.join(dir, 'live.sock')
}

/**
 * Start and stop are chained on one promise. Each has awaits between checking
 * the module state and changing it, so an unserialized off-then-on could let a
 * fresh start finish while the old stop was still running — the stop then
 * nulled the server and deleted the endpoint file under a handle that said on.
 */
let transitions: Promise<unknown> = Promise.resolve()
function serialized<T>(work: () => Promise<T>): Promise<T> {
  const run = transitions.then(work, work)
  transitions = run.then(
    () => undefined,
    () => undefined
  )
  return run
}

export function startLive(hooks: LiveHooks): Promise<LiveHandle> {
  return serialized(() => startLiveNow(hooks))
}

export function stopLive(): Promise<void> {
  return serialized(stopLiveNow)
}

function tokenMatches(presented: unknown, expected: string): boolean {
  if (typeof presented !== 'string') return false
  const a = Buffer.from(presented, 'utf8')
  const b = Buffer.from(expected, 'utf8')
  return a.length === b.length && timingSafeEqual(a, b)
}

async function startLiveNow(hooks: LiveHooks): Promise<LiveHandle> {
  if (handle) return handle

  const dir = liveDir()
  await mkdir(dir, { recursive: true })
  const token = randomBytes(32).toString('hex')
  const socketPath = socketPathFor(dir)
  if (process.platform !== 'win32') await rm(socketPath, { force: true }).catch(() => {})

  server = createServer((socket) => {
    open.add(socket)
    const connection = ++connections
    let agent: string | null = null
    socket.on('close', () => {
      open.delete(socket)
      hooks.withdraw?.(connection)
    })
    socket.setEncoding('utf8')

    let authed = false
    let buffer = ''
    const reply = (value: unknown): void => {
      // A held change can be answered after its agent has gone.
      if (socket.writable) socket.write(`${JSON.stringify(value)}\n`)
    }

    socket.on('data', (chunk: string) => {
      buffer += chunk
      if (Buffer.byteLength(buffer, 'utf8') > MAX_MESSAGE_BYTES) {
        reply({ ok: false, error: 'message too large' })
        socket.end()
        return
      }
      // Newline-delimited JSON. A binder can be megabytes, so a request is not
      // assumed to arrive in one chunk.
      let cut = buffer.indexOf('\n')
      while (cut >= 0) {
        const line = buffer.slice(0, cut)
        buffer = buffer.slice(cut + 1)
        cut = buffer.indexOf('\n')
        if (!line.trim()) continue

        let msg: {
          id?: number
          verb?: string
          token?: string
          session?: unknown
          focus?: string
          expectedRevision?: number
          agent?: unknown
          canWait?: unknown
        }
        try {
          msg = JSON.parse(line)
        } catch {
          reply({ ok: false, error: 'bad json' })
          socket.end()
          return
        }

        if (!authed) {
          // The token must be the first thing said. Anything else and the
          // connection ends without revealing whether the token was close.
          if (msg.verb !== 'hello' || !tokenMatches(msg.token, token)) {
            reply({ id: msg.id, ok: false, error: 'unauthorized' })
            socket.end()
            return
          }
          authed = true
          reply({ id: msg.id, ok: true })
          continue
        }

        void (async () => {
          try {
            if (msg.verb === 'pull') {
              const got = await hooks.pull()
              reply({
                id: msg.id,
                ok: true,
                session: got.session,
                path: got.path,
                documentId: got.documentId,
                currentPage: got.currentPage ?? null,
                revision: got.revision,
                writeMode: got.writeMode,
                openEdits: got.openEdits
              })
            } else if (msg.verb === 'push') {
              agent ??= plainText(msg.agent, 60)
              await hooks.push(
                msg.session,
                typeof msg.focus === 'string' ? msg.focus : null,
                typeof msg.expectedRevision === 'number' ? msg.expectedRevision : undefined,
                {
                  connection,
                  agent,
                  canWait: msg.canWait === true,
                  waiting: (expiresInMs) => reply({ id: msg.id, waiting: true, expiresInMs }),
                  connected: () => handle !== null && open.has(socket) && socket.writable
                }
              )
              reply({ id: msg.id, ok: true })
            } else if (msg.verb === 'withdraw') {
              hooks.withdraw?.(connection)
              reply({ id: msg.id, ok: true })
            } else {
              reply({ id: msg.id, ok: false, error: `unknown verb: ${String(msg.verb)}` })
            }
          } catch (error) {
            reply({ id: msg.id, ok: false, error: String((error as Error).message ?? error) })
          }
        })()
      }
    })
    socket.on('error', () => socket.destroy())
  })

  await new Promise<void>((resolve, reject) => {
    server!.once('error', reject)
    // Node's defaults are false; spell them out so a future refactor cannot
    // accidentally opt a Windows named pipe into machine-wide access.
    server!.listen({ path: socketPath, readableAll: false, writableAll: false }, resolve)
  })
  // Perms after listen: the socket file does not exist until then. Windows
  // named pipes are not files and carry their own ACLs.
  if (process.platform !== 'win32') await chmod(socketPath, 0o600).catch(() => {})

  const endpointFile = liveEndpointFile()
  await writeFile(endpointFile, JSON.stringify({ socketPath, token }, null, 2), { mode: 0o600 })
  await chmod(endpointFile, 0o600).catch(() => {})

  handle = { socketPath, token, endpointFile }
  activeHooks = hooks
  return handle
}

async function stopLiveNow(): Promise<void> {
  const current = handle
  handle = null
  // Off means off now: nothing more is read while the last replies go out.
  for (const socket of open) socket.removeAllListeners('data')
  // Refuse whatever is waiting, then give those replies one turn to leave.
  activeHooks?.stopping?.()
  activeHooks = null
  await new Promise<void>((resolve) => setImmediate(resolve))
  for (const socket of open) {
    // `end` flushes the replies. A peer that never reads cannot hold up a quit.
    const giveUp = setTimeout(() => socket.destroy(), 500)
    socket.once('close', () => clearTimeout(giveUp))
    socket.end(() => socket.destroy())
  }
  open.clear()
  await new Promise<void>((resolve) => (server ? server.close(() => resolve()) : resolve()))
  server = null
  if (current) {
    // Remove the endpoint FIRST: a client that reads it after this point must
    // not be told to dial a socket that is already gone.
    await rm(current.endpointFile, { force: true }).catch(() => {})
    if (process.platform !== 'win32') await rm(current.socketPath, { force: true }).catch(() => {})
  }
}
