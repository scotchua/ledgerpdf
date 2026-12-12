import type { BinderComment, CommentKind } from './source-comments'

/** Rows one summary may hold; a larger binder is refused rather than cut short silently. */
export const COMMENT_SUMMARY_MAX_ROWS = 5000

const KIND_LABEL: Record<CommentKind, string> = {
  Text: 'Note', Highlight: 'Highlight', Underline: 'Underline', StrikeOut: 'Strikethrough'
}

export const COMMENT_SUMMARY_HEADER =
  ['Binder page', 'Source', 'Source page', 'Type', 'Author', 'Comment', 'Replies'] as const

/**
 * Comment text and authors are untrusted PDF content. A spreadsheet runs a cell that starts with
 * =, +, -, @, tab or carriage return as a formula, so such a cell is written as text with a
 * leading apostrophe. Control characters other than line breaks are dropped.
 */
export function safeCell(value: string): string {
  // eslint-disable-next-line no-control-regex
  const clean = value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
  const guarded = /^[=+\-@\t\r]/.test(clean) ? `'${clean}` : clean
  return /[",\r\n]/.test(guarded) ? `"${guarded.replace(/"/g, '""')}"` : guarded
}

const replyText = (comment: BinderComment): string =>
  (comment.replies ?? []).map(reply =>
    `${'  '.repeat(reply.depth - 1)}${reply.author ? `${reply.author}: ` : ''}${reply.contents}`).join('\n')

/** One CSV row per listed comment, in binder reading order, replies folded into the last column. */
export function commentSummaryCsv(rows: readonly BinderComment[], sourceName: (row: BinderComment) => string): string {
  if (rows.length > COMMENT_SUMMARY_MAX_ROWS)
    throw new Error(`The binder lists more than ${COMMENT_SUMMARY_MAX_ROWS} comments; filter it before exporting.`)
  const lines = [COMMENT_SUMMARY_HEADER.join(',')]
  for (const row of rows) {
    lines.push([
      String(row.binderPage), safeCell(sourceName(row)), String(row.sourcePage), KIND_LABEL[row.kind],
      safeCell(row.author ?? ''), safeCell(row.contents ?? ''), safeCell(replyText(row))
    ].join(','))
  }
  // A byte-order mark lets Excel read accented and non-Latin text as UTF-8.
  return `﻿${lines.join('\r\n')}\r\n`
}
