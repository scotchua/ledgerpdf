import { NATIVE_NOTE_SIZE, type NativeNoteOpenRequest } from '../../shared/native-note'
import { binderPageOriginal } from './edit-copy-original'
import type { Session } from './session'

/**
 * Which page a native sticky note would go on: the page the person is viewing,
 * resolved through its permanent id to its exact source PDF, fingerprint,
 * physical page and the binder's extra rotation. Only a saved record is read;
 * the main process re-verifies every claim before anything opens.
 */
export type NativeNotePage =
  | { available: true; pageId: string; pageNumber: number; name: string; sourcePage: number; sourcePages: number;
      request: NativeNoteOpenRequest }
  | { available: false; pageId: string; pageNumber: number; reason: string }

export function nativeNotePage(session: Session, pageId: string | null | undefined): NativeNotePage | null {
  const original = binderPageOriginal(session, pageId)
  if (!original) return null
  if (!original.available) return original
  const page = session.pages.find((candidate) => candidate.id === original.pageId)
  if (!page) return { available: false, pageId: original.pageId, pageNumber: original.pageNumber,
    reason: 'This page is no longer in the binder.' }
  return { ...original, request: { ...original.request, rotate: ((page.rotate % 360) + 360) % 360 } }
}

/**
 * Where the note center will really sit. A note that would overhang the page is
 * moved inward, exactly as the engine does, so the marker never promises a spot
 * the saved note cannot have. `width` and `height` are the displayed page in points.
 */
export function clampedCenter(nx: number, ny: number, width: number, height: number): { nx: number; ny: number } {
  const half = NATIVE_NOTE_SIZE / 2
  const x = Math.min(Math.max(nx * width, half), width - half)
  const y = Math.min(Math.max(ny * height, half), height - half)
  return { nx: x / width, ny: y / height }
}
