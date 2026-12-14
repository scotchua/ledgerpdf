/**
 * Tool groups, so an agent can load only the LedgerPDF tools a job needs.
 *
 * 108 tools cost an agent context on every turn. A client that only builds
 * binders does not need form authoring or standalone PDF copies. Set
 * LEDGERPDF_TOOLS to a comma list of group names, for example
 * `LEDGERPDF_TOOLS=binder,review`. Unset or empty loads every tool, so
 * existing setups are unchanged.
 */

export const TOOL_GROUPS = ['binder', 'review', 'bookmarks', 'pdf', 'forms', 'intelligence'] as const
export type ToolGroup = (typeof TOOL_GROUPS)[number]

export const TOOL_GROUP_HELP: Record<ToolGroup, string> = {
  binder: 'open, save, import, arrange, read, find, export and undo a binder',
  review: 'tick, tie and foot: marks, tapes, stamps, connectors, footing review',
  bookmarks: 'bookmarks, bookmark templates and repagination',
  pdf: 'standalone PDF copies: OCR, redaction, crop, notes, compare, export, stamp',
  forms: 'PDF form fields: read, fill, batch fill and author',
  intelligence: 'local Document Intelligence: OCR, layout, tables, financial checks, Office export, tax forms, separation, templates and batch'
}

const REVIEW = new Set([
  'binder_place_mark', 'binder_place_connector', 'binder_connector_peer', 'binder_legend',
  'binder_draw', 'binder_annotations', 'binder_mark_inventory', 'binder_calculator_memory',
  'binder_tape_rows', 'binder_tape_grand_total', 'binder_remove_marks', 'binder_add_tape',
  'binder_append_found_figure', 'binder_tie', 'binder_foot', 'binder_review_queue',
  'binder_follow_up_footing_exception', 'binder_disposition_footing_exception',
  'binder_set_reviewer', 'binder_export_stamp_library', 'binder_import_stamp_library',
  'binder_import_graphic_stamp', 'binder_graphic_stamps', 'binder_place_graphic_stamp'
])

const BOOKMARKS = new Set([
  'binder_bookmarks', 'binder_capture_bookmark_template', 'binder_export_bookmark_template',
  'binder_import_bookmark_template', 'binder_preview_repagination', 'binder_apply_repagination',
  'binder_add_bookmark', 'binder_add_section', 'binder_rename_bookmark'
])

/** The group a tool belongs to, from its name. */
export function toolGroup(name: string): ToolGroup {
  if (name.startsWith('document_')) return 'intelligence'
  if (name.startsWith('form_')) return 'forms'
  if (REVIEW.has(name)) return 'review'
  if (BOOKMARKS.has(name)) return 'bookmarks'
  if (name.startsWith('binder_')) return 'binder'
  return 'pdf'
}

/**
 * Parse LEDGERPDF_TOOLS. Returns null for "every tool". Unknown names are
 * returned separately so the server can say so instead of silently loading
 * less than the person asked for.
 */
export function parseToolGroups(value: string | undefined): { groups: Set<ToolGroup> | null; unknown: string[] } {
  const names = (value ?? '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean)
  if (!names.length || names.includes('all')) return { groups: null, unknown: [] }
  const groups = new Set<ToolGroup>()
  const unknown: string[] = []
  for (const name of names) {
    if ((TOOL_GROUPS as readonly string[]).includes(name)) groups.add(name as ToolGroup)
    else unknown.push(name)
  }
  // An entirely unknown list must not leave the agent with no tools at all.
  if (!groups.size) return { groups: null, unknown }
  // Review and bookmark tools act on a binder, so the binder basics always load.
  if (groups.has('review') || groups.has('bookmarks')) groups.add('binder')
  return { groups, unknown }
}
