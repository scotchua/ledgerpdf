import type { CompareRangeRow } from '../../../shared/compare-pages'

export function overviewCategory(row: CompareRangeRow): string {
  if (row.kind === 'beforeOnly') return 'Before only'
  if (row.kind === 'afterOnly') return 'After only'
  if (row.kind === 'unavailable') return 'Comparison unavailable'
  if (row.appearanceChanged || row.transparencyChanged || row.geometryChanged || row.textChanged === true)
    return 'Change found'
  if (row.textChanged === null || row.textTruncated) return 'Partial text evidence'
  return 'No sampled change found'
}

export function overviewFlags(row: CompareRangeRow): string[] {
  if (row.kind !== 'pair') return []
  const flags: string[] = []
  if (row.textChanged === true) flags.push('Native text changed')
  if (row.textChanged === null) flags.push('Native text unavailable')
  if (row.textTruncated) flags.push('Native text limited')
  if (row.appearanceChanged) flags.push('Sampled appearance changed')
  if (row.transparencyChanged) flags.push('Underlying ink or transparency changed')
  if (row.geometryChanged) flags.push('Page geometry changed')
  return flags
}
