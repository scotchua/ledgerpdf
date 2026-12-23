import type { PrintPreflightPage } from './print-preflight'

const BOXES = [
  ['mediaBox', 'Media box'], ['cropBox', 'Crop box'], ['trimBox', 'Trim box'],
  ['bleedBox', 'Bleed box'], ['artBox', 'Art box']
] as const

export interface PageBoxGroup {
  pageNumbers: number[]
  /** Page numbers with runs collapsed, such as "1-3, 5". */
  pages: string
  rotate: number
  boxes: { label: string; text: string }[]
  /** What differs from the largest group; empty for that group itself. */
  differs: string[]
}

export function pageRanges(numbers: readonly number[]): string {
  const runs: [number, number][] = []
  for (const value of numbers) {
    const run = runs.at(-1)
    if (run && value === run[1] + 1) run[1] = value
    else runs.push([value, value])
  }
  return runs.map(([first, last]) => first === last ? `${first}` : `${first}-${last}`).join(', ')
}

function describe(page: PrintPreflightPage, key: (typeof BOXES)[number][0]): string {
  const box = page.boxes[key]
  if (!box) return 'Not set'
  const inches = (units: number): string => (units * page.userUnit / 72).toFixed(2)
  const media = page.boxes.mediaBox
  const sideways = page.rotate === 90 || page.rotate === 270
  const width = inches(box[2] - box[0]), height = inches(box[3] - box[1])
  const size = sideways ? `${height} × ${width} in` : `${width} × ${height} in`
  if (key === 'mediaBox') return size
  // Offsets come from the unrotated file coordinates, which the section states.
  const left = inches(box[0] - media[0]), bottom = inches(box[1] - media[1])
  if (Number(left) === 0 && Number(bottom) === 0) return size
  return `${size}, starts ${left} in right and ${bottom} in up from the media box corner`
}

/** Group pages whose boxes and rotation read the same, to the nearest 0.01 inch. */
export function groupPageBoxes(pages: readonly PrintPreflightPage[]): PageBoxGroup[] {
  const found = new Map<string, Omit<PageBoxGroup, 'pages' | 'differs'>>()
  for (const page of pages) {
    const boxes = BOXES.map(([key, label]) => ({ label, text: describe(page, key) }))
    const id = JSON.stringify([page.rotate, boxes])
    const group = found.get(id)
    if (group) group.pageNumbers.push(page.pageNumber)
    else found.set(id, { pageNumbers: [page.pageNumber], rotate: page.rotate, boxes })
  }
  const groups = [...found.values()]
  // The first of the largest groups is what the others are compared with.
  const most = Math.max(0, ...groups.map(group => group.pageNumbers.length))
  const usual = groups.find(group => group.pageNumbers.length === most)
  return groups.map(group => ({
    ...group,
    pages: pageRanges(group.pageNumbers),
    differs: !usual || group === usual ? [] : [
      ...group.boxes.filter((box, index) => box.text !== usual.boxes[index].text).map(box => box.label.toLowerCase()),
      ...(group.rotate !== usual.rotate ? ['rotation'] : [])
    ]
  }))
}
