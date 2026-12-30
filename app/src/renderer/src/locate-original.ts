import { isPrivateDocumentFile } from '../../shared/document-edit'
import { BINDER_SOURCE_ID, type ProbeWire, type Session, type SourceDoc, type SourceKind } from './session'

/**
 * Locate original: point a reviewed source at the file that was moved or renamed.
 *
 * Everything here is pure. The window supplies the person's choice of file (the
 * existing relink chooser, which also grants read access to that one path) and
 * the engine's probe of it; this module decides whether that file is the exact
 * document that was reviewed, and if so changes ONE field: the matching source's
 * `path`. Page ids, marks, tapes, exceptions, journal and every other identity
 * are carried over untouched, and nothing in the result names a path or digest
 * for display.
 *
 * Identity is the SHA-256 recorded when the source was imported, plus the exact
 * byte size, the document kind and the page count. A matching name, size or date
 * proves nothing on its own and is never enough.
 */

const SHA256 = /^[0-9a-f]{64}$/

/** Why a source cannot be relocated, or why a chosen file was not accepted. */
export type LocateRefusal =
  | 'unknown-source'
  | 'working-copy'
  | 'missing-identity'
  | 'unreadable-candidate'
  | 'wrong-source'
  | 'same-location'

export type RelocateResult =
  | { ok: true; session: Session; sourceId: string; sha256: string; from: string; to: string }
  | { ok: false; reason: LocateRefusal }

/** One reviewed source the preparer can choose to locate. */
export interface LocatableSource {
  id: string
  name: string
  kind: SourceKind
  nPages: number
  /** Binder pages that come from this source. */
  pageCount: number
  /** False when it has no usable saved identity, so it can never be adopted. */
  canLocate: boolean
}

function recordedIdentity(source: SourceDoc): { sha256: string; size: number } | null {
  const fingerprint = source.fingerprint as Partial<{ sha256: unknown; size: unknown }> | undefined
  if (!fingerprint || typeof fingerprint.sha256 !== 'string' || !SHA256.test(fingerprint.sha256)) return null
  if (typeof fingerprint.size !== 'number' || !Number.isSafeInteger(fingerprint.size) || fingerprint.size < 0) return null
  return { sha256: fingerprint.sha256, size: fingerprint.size }
}

/** A file the app made: the reopened binder's snapshot, or an edited version of the document. */
function ownFile(source: SourceDoc): boolean {
  return source.id === BINDER_SOURCE_ID || isPrivateDocumentFile(source.path)
}

/** The kind a probe describes, or null for one this app does not know. */
function probedKind(probe: ProbeWire): SourceKind | null {
  if (probe.kind === undefined || probe.kind === 'pdf') return 'pdf'
  if (probe.kind === 'image' || probe.kind === 'sheet' || probe.kind === 'document') return probe.kind
  return null
}

/**
 * The reviewed sources behind this binder's pages, in binder order.
 *
 * The reopened binder's own private working snapshot is never offered: it is
 * created and discarded by the app and is not a reviewed original.
 */
export function locatableSources(session: Session): LocatableSource[] {
  const pageCounts = new Map<string, number>()
  for (const page of session.pages) pageCounts.set(page.source, (pageCounts.get(page.source) ?? 0) + 1)
  return session.sources.flatMap((source) => {
    const pageCount = pageCounts.get(source.id)
    if (!pageCount || ownFile(source)) return []
    return [{
      id: source.id,
      name: source.name,
      kind: source.kind,
      nPages: source.nPages,
      pageCount,
      canLocate: recordedIdentity(source) !== null
    }]
  })
}

/** Refusal that applies before any file is chosen, or null when one may be chosen. */
export function locateRefusalFor(session: Session, sourceId: string): LocateRefusal | null {
  const source = session.sources.find((candidate) => candidate.id === sourceId)
  if (!source || !session.pages.some((page) => page.source === sourceId)) return 'unknown-source'
  if (ownFile(source)) return 'working-copy'
  if (recordedIdentity(source) === null) return 'missing-identity'
  return null
}

/**
 * Re-point `sourceId` at the probed file, or say why not. A refusal returns no
 * session at all, so a caller cannot apply a half-checked result by mistake.
 */
export function relocateSource(session: Session, sourceId: string, probe: ProbeWire | null | undefined): RelocateResult {
  const early = locateRefusalFor(session, sourceId)
  if (early) return { ok: false, reason: early }
  const source = session.sources.find((candidate) => candidate.id === sourceId)!
  const recorded = recordedIdentity(source)!

  if (!probe || typeof probe.path !== 'string' || !probe.path) return { ok: false, reason: 'unreadable-candidate' }
  const candidate = probe.fingerprint as Partial<{ sha256: unknown; size: unknown }> | undefined
  if (!candidate || typeof candidate.sha256 !== 'string' || !SHA256.test(candidate.sha256) ||
      typeof candidate.size !== 'number' || !Number.isSafeInteger(candidate.size)) {
    return { ok: false, reason: 'unreadable-candidate' }
  }
  if (candidate.sha256 !== recorded.sha256 || candidate.size !== recorded.size ||
      probedKind(probe) !== source.kind || !Number.isSafeInteger(probe.n_pages) ||
      probe.n_pages !== source.nPages) {
    return { ok: false, reason: 'wrong-source' }
  }
  if (probe.path === source.path) return { ok: false, reason: 'same-location' }

  return {
    ok: true,
    sourceId,
    sha256: recorded.sha256,
    from: source.path,
    to: probe.path,
    session: {
      ...session,
      sources: session.sources.map((entry) => (entry.id === sourceId ? { ...entry, path: probe.path } : entry))
    }
  }
}

/**
 * Carry a relocation back through undo or redo snapshots.
 *
 * Each snapshot is a whole session, so one that still named the old path would
 * put the missing file back the moment it was restored. Only a snapshot whose
 * copy of this source has the same id, the same recorded SHA-256 and the old
 * path is changed, and only that path. The list keeps its length and order, so
 * every earlier edit stays undoable and redoable on the relocated source.
 */
export function relocateHistory(
  snapshots: readonly Session[],
  relocation: { sourceId: string; sha256: string; from: string; to: string }
): Session[] {
  return snapshots.map((snapshot) => {
    const held = snapshot.sources.find((source) => source.id === relocation.sourceId)
    if (!held || held.path !== relocation.from || held.fingerprint?.sha256 !== relocation.sha256) return snapshot
    return {
      ...snapshot,
      sources: snapshot.sources.map((source) =>
        source.id === relocation.sourceId ? { ...source, path: relocation.to } : source)
    }
  })
}

/**
 * One person's Locate original request, held from the moment the file was
 * chosen and probed until the change commits or is refused.
 */
export interface LocateTicket {
  /** The binder generation in this window when the person asked. */
  documentId: string
  sourceId: string
  /** The source exactly as recorded when the person asked (id, path, identity). */
  before: SourceDoc
  /** The probe of the exact file that was chosen. */
  probe: ProbeWire
}

/**
 * The state updater for a locate. It is PURE and safe to replay: it reads only
 * its arguments, touches no ref, stack or status, and decides against the
 * state it is actually given, which is the newest state at commit time and not
 * the one the person last saw. It returns `prev` itself (the same object) for
 * any refusal, so React keeps the state and nothing downstream changes.
 *
 * Refused unless ALL of these still hold: the binder generation is the one the
 * person asked in, this source still has the recorded id, original path,
 * identity, kind and page count, it is still eligible, and the chosen file is
 * still the exact same document. Unrelated edits are allowed and are carried.
 */
export function commitRelocation(prev: Session, ticket: LocateTicket, liveDocumentId: string): Session {
  if (liveDocumentId !== ticket.documentId) return prev
  if (!sameRecordedSource(ticket.before, prev.sources.find((source) => source.id === ticket.sourceId))) return prev
  const result = relocateSource(prev, ticket.sourceId, ticket.probe)
  return result.ok ? result.session : prev
}

/**
 * Committed-state check, run once after a render commits. Says whether the
 * change from `committedBefore` to `committed` is this ticket's relocation and,
 * only then, returns the undo and redo stacks carried onto the new path. It
 * returns null for anything else (refused, switched document, source removed
 * or changed, a different path), so a caller changes no history and announces
 * no success. Pure: the caller owns the stacks and assigns the result.
 */
export function settleCommittedRelocation(
  committedBefore: Session,
  committed: Session,
  ticket: LocateTicket,
  liveDocumentId: string,
  stacks: { past: readonly Session[]; future: readonly Session[] }
): { past: Session[]; future: Session[] } | null {
  if (committedBefore === committed || liveDocumentId !== ticket.documentId) return null
  const was = committedBefore.sources.find((source) => source.id === ticket.sourceId)
  const now = committed.sources.find((source) => source.id === ticket.sourceId)
  if (!was || !now || !sameRecordedSource(ticket.before, was)) return null
  if (typeof ticket.probe.path !== 'string' || !sameRecordedSource({ ...was, path: ticket.probe.path }, now)) return null
  const relocation = { sourceId: was.id, sha256: was.fingerprint!.sha256, from: was.path, to: now.path }
  return {
    past: relocateHistory(stacks.past, relocation),
    future: relocateHistory(stacks.future, relocation)
  }
}

/** Whether a source is still exactly what it was when a locate began. */
export function sameRecordedSource(before: SourceDoc | undefined, now: SourceDoc | undefined): boolean {
  return !!before && !!now && before.id === now.id && before.path === now.path &&
    before.kind === now.kind && before.nPages === now.nPages &&
    before.fingerprint?.sha256 === now.fingerprint?.sha256 &&
    before.fingerprint?.size === now.fingerprint?.size
}

/** Plain status text. Never includes a path, a digest or the chosen file's name. */
export function locateRefusalMessage(reason: LocateRefusal, sourceName: string): string {
  switch (reason) {
    case 'unknown-source':
      return 'That source is no longer part of this binder. The binder was not changed.'
    case 'working-copy':
      return 'These pages are stored in the open document itself, so there is no separate original to locate. The binder was not changed.'
    case 'missing-identity':
      return `${sourceName} was added without a saved identity check, so no replacement can be verified as the same document. The binder was not changed.`
    case 'unreadable-candidate':
      return `That file could not be read as a source. The binder was not changed.`
    case 'wrong-source':
      return `That file is not the same document that was reviewed as ${sourceName}. The binder was not changed.`
    case 'same-location':
      return `${sourceName} is already linked to that file. The binder was not changed.`
  }
}
