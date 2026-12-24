/**
 * Where tapes and text notes are really drawn.
 *
 * The engine keeps both whole on the page: a tape near an edge moves inward,
 * and a note whose box is too small grows. The screen must show the same
 * thing, so these mirror `center_on_page` in engine geometry.py and
 * `note_layout` in engine shapes.py. scripts/verify-marks-on-page.mjs compares
 * them with the engine itself.
 *
 * Neither function changes what is stored. The person's own position and
 * corners stay as they left them.
 */

export const NOTE_FONT_SIZE = 11
export const NOTE_PAD = 4
export const NOTE_LINE_HEIGHT = 13
const NOTE_DESCENT = 2.5

/** Helvetica's published advances, in thousandths of an em, for bytes 32 to 255 of WinAnsi. */
const WIDTHS_FROM_SPACE = [
  278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
  556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
  1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
  667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
  333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
  556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 350,
  556, 350, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 350, 611, 350,
  350, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 350, 500, 667,
  278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333,
  400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611,
  667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
  722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
  556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278,
  556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500
]

/** The whole table by WinAnsi byte, the shape the engine's `helvetica_widths()` returns. */
export function helveticaWidths(): number[] {
  return [...new Array<number>(32).fill(0), ...WIDTHS_FROM_SPACE]
}

/** WinAnsi bytes 0x80 to 0x9F, where the encoding differs from Unicode. */
const WINANSI_HIGH = new Map<number, number>([
  [0x20ac, 0x80], [0x201a, 0x82], [0x0192, 0x83], [0x201e, 0x84], [0x2026, 0x85], [0x2020, 0x86],
  [0x2021, 0x87], [0x02c6, 0x88], [0x2030, 0x89], [0x0160, 0x8a], [0x2039, 0x8b], [0x0152, 0x8c],
  [0x017d, 0x8e], [0x2018, 0x91], [0x2019, 0x92], [0x201c, 0x93], [0x201d, 0x94], [0x2022, 0x95],
  [0x2013, 0x96], [0x2014, 0x97], [0x02dc, 0x98], [0x2122, 0x99], [0x0161, 0x9a], [0x203a, 0x9b],
  [0x0153, 0x9c], [0x017e, 0x9e], [0x0178, 0x9f]
])

function winAnsiByte(code: number): number | undefined {
  if (code < 0x80 || (code >= 0xa0 && code <= 0xff)) return code
  return WINANSI_HIGH.get(code)
}

/** One character as the export prints it. One the font lacks prints as [U+XXXX]. */
function printed(ch: string): string {
  const code = ch.codePointAt(0)!
  return winAnsiByte(code) === undefined ? `[U+${code.toString(16).toUpperCase().padStart(4, '0')}]` : ch
}

function advance(ch: string): number {
  const byte = winAnsiByte(ch.codePointAt(0)!)
  if (byte !== undefined) return byte < 32 ? 0 : WIDTHS_FROM_SPACE[byte - 32]
  let total = 0
  for (const c of printed(ch)) total += WIDTHS_FROM_SPACE[c.charCodeAt(0) - 32]
  return total
}

/** A line of a note exactly as the export prints it. */
export function printedLine(line: string): string {
  return Array.from(line, printed).join('')
}

/**
 * The nearest center that keeps a w x h mark on a pageW x pageH page, all in
 * points. A center that already fits comes back unchanged. A mark larger than
 * the page is centered.
 */
export function centerOnPage(
  nx: number, ny: number, w: number, h: number, pageW: number, pageH: number
): { nx: number; ny: number } {
  const axis = (at: number, size: number, page: number): number => {
    const half = size / (2 * page)
    return half > 0.5 ? 0.5 : Math.min(1 - half, Math.max(half, at))
  }
  return { nx: axis(nx, w, pageW), ny: axis(ny, h, pageH) }
}

function noteText(text: string): string {
  const kept = Array.from(text.replace(/\r\n?/g, '\n').replace(/\t/g, '    '))
    .filter((ch) => ch === '\n' || ch.codePointAt(0)! >= 32)
    .join('')
  return kept.replace(/^[ \n]+/, '').replace(/[ \n]+$/, '')
}

function wrapText(text: string, width: number): string[] {
  const limit = (width * 1000) / NOTE_FONT_SIZE + 0.01
  const lines: string[] = []
  for (const para of text.split('\n')) {
    let line = ''
    let used = 0
    for (const word of para.split(' ')) {
      const chars = Array.from(word)
      const size = chars.reduce((sum, ch) => sum + advance(ch), 0)
      const gap = line ? advance(' ') : 0
      if (used + gap + size <= limit) {
        line += (line ? ' ' : '') + word
        used += gap + size
        continue
      }
      if (line) lines.push(line)
      line = ''
      used = 0
      for (const ch of chars) {
        const step = advance(ch)
        if (line && used + step > limit) {
          lines.push(line)
          line = ''
          used = 0
        }
        line += ch
        used += step
      }
    }
    lines.push(line)
  }
  return lines
}

export interface NoteLayout {
  /** The drawn box, normalized to the displayed page. */
  x0: number
  y0: number
  x1: number
  y1: number
  lines: string[]
  /** False when even the whole page cannot show every word. */
  fitsPage: boolean
}

/**
 * The box a text note is drawn in and its lines. A box that holds its words
 * stays as drawn. One that is too small grows down, then up from the bottom
 * edge, and gets wider only when a character would not fit or the lines would
 * run past the page.
 */
export function noteLayout(
  raw: string, nx: number, ny: number, nx2: number, ny2: number, pageW: number, pageH: number
): NoteLayout {
  let x0 = Math.min(nx, nx2)
  let x1 = Math.max(nx, nx2)
  let y0 = Math.min(ny, ny2)
  let y1 = Math.max(ny, ny2)
  const text = noteText(raw)
  if (!text) return { x0, y0, x1, y1, lines: [''], fitsPage: true }
  let widest = 0
  for (const ch of text) if (ch !== '\n') widest = Math.max(widest, advance(ch))
  const needW = (widest * NOTE_FONT_SIZE) / 1000 + 2 * NOTE_PAD
  if ((x1 - x0) * pageW < needW) {
    x1 = Math.min(1, x0 + needW / pageW)
    x0 = x1 - needW / pageW
  }
  let lines: string[]
  let needH: number
  let fits: boolean
  for (;;) {
    lines = wrapText(text, (x1 - x0) * pageW - 2 * NOTE_PAD)
    const usedH = NOTE_PAD + NOTE_FONT_SIZE + (lines.length - 1) * NOTE_LINE_HEIGHT + NOTE_DESCENT
    needH = (lines.length * NOTE_LINE_HEIGHT + 2 * NOTE_PAD) / pageH
    fits = (y1 - y0) * pageH >= usedH
    if (fits || needH <= 1 || x1 - x0 >= 1) break
    const wider = Math.min(1, (x1 - x0) * 2)
    x1 = Math.min(1, x0 + wider)
    x0 = x1 - wider
  }
  if (!fits) {
    y0 = Math.max(0, Math.min(y0, 1 - needH))
    y1 = y0 + needH
  }
  return { x0, y0, x1, y1, lines, fitsPage: x0 >= -1e-9 && y1 <= 1 + 1e-9 }
}
