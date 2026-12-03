import path from 'node:path'

// Image formats materialized by engine/workpaper_engine/images.py.
export const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'jpe', 'gif', 'bmp', 'tif', 'tiff', 'webp'] as const
export const SHEET_EXTS = ['xlsx', 'xlsm', 'csv'] as const
export const DOC_EXTS = ['md', 'markdown', 'docx'] as const
export const SOURCE_EXTS = ['pdf', ...SHEET_EXTS, ...DOC_EXTS, ...IMAGE_EXTS] as const

export function isSourcePath(file: string): boolean {
  return (SOURCE_EXTS as readonly string[]).includes(path.extname(file).slice(1).toLowerCase())
}

export function isImagePath(file: string): boolean {
  return (IMAGE_EXTS as readonly string[]).includes(path.extname(file).slice(1).toLowerCase())
}
