import { lstatSync, realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { isEditCopyStagePath, sha256FileSync } from './edit-copy-file'

const MAX_BYTES = 128 * 1024 * 1024

export function isReservedPropertyFile(file: string): boolean {
  const name = path.basename(file).toLowerCase()
  return isEditCopyStagePath(file) || (name.startsWith('.') && name.endsWith('.wpt-working.pdf'))
}

export interface PropertyFileRevision { canonical: string; dev: bigint; ino: bigint; sha256: string }
export function propertyFileRevision(chosen: string): PropertyFileRevision {
  try {
    const canonical = realpathSync(chosen)
    if ([chosen, canonical].some(file => path.extname(file).toLowerCase() !== '.pdf' || isReservedPropertyFile(file)))
      throw new Error()
    const before = statSync(canonical, { bigint: true })
    if (!before.isFile() || before.size > BigInt(MAX_BYTES)) throw new Error()
    const sha256 = sha256FileSync(canonical, MAX_BYTES)
    const after = statSync(canonical, { bigint: true })
    if (before.dev !== after.dev || before.ino !== after.ino || before.size !== after.size ||
        before.mtimeNs !== after.mtimeNs || realpathSync(chosen) !== canonical) throw new Error()
    return { canonical, dev: before.dev, ino: before.ino, sha256 }
  } catch { throw new Error('DOC_PROPERTIES_SOURCE_CHANGED') }
}

export function samePropertyRevision(a: PropertyFileRevision, b: PropertyFileRevision): boolean {
  return a.canonical === b.canonical && a.dev === b.dev && a.ino === b.ino && a.sha256 === b.sha256
}

export function newPropertyDestination(chosen: string): string {
  try {
    const output = path.resolve(chosen)
    const canonical = path.join(realpathSync(path.dirname(output)), path.basename(output))
    if ([output, canonical].some(file => path.extname(file).toLowerCase() !== '.pdf' || isReservedPropertyFile(file)))
      throw new Error()
    try { lstatSync(canonical) } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return canonical
      throw error
    }
  } catch { throw new Error('DOC_PROPERTIES_WRITE_FAILED') }
  throw new Error('DOC_PROPERTIES_OUTPUT_EXISTS')
}
