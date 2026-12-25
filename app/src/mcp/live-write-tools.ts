/**
 * Every tool that may change the binder open in LedgerPDF.
 *
 * Approval itself does not depend on this list: the app holds whatever arrives
 * on its live socket, named here or not. The list decides which calls stand in
 * line behind a change that is waiting, and it makes a new writing tool a
 * deliberate addition: the server refuses a live change from a tool that is
 * missing here, and scripts/verify-live-approval.ts fails until every
 * registered tool has been sorted as writing or not.
 */
export const LIVE_WRITE_TOOLS: ReadonlySet<string> = new Set([
  'binder_add_bookmark',
  'binder_add_cover',
  'binder_add_folder',
  'binder_add_note',
  'binder_add_pdfs',
  'binder_add_section',
  'binder_add_tape',
  'binder_append_found_figure',
  'binder_apply_repagination',
  'binder_calculator_memory',
  'binder_crop_pages',
  'binder_delete_pages',
  'binder_disposition_footing_exception',
  'binder_draw',
  'binder_export',
  'binder_follow_up_footing_exception',
  'binder_foot',
  'binder_import_graphic_stamp',
  'binder_import_stamp_library',
  'binder_legend',
  'binder_move_pages',
  'binder_place_connector',
  'binder_place_graphic_stamp',
  'binder_place_mark',
  'binder_record_handoff',
  'binder_remove_marks',
  'binder_rename_bookmark',
  'binder_revert_run',
  'binder_rotate_pages',
  'binder_set_reviewer',
  'binder_set_status',
  'binder_tie'
])

/** Change the working binder standalone, and refuse outright on the open one. */
export const REFUSED_WHEN_LIVE: ReadonlySet<string> = new Set(['binder_new', 'binder_open', 'binder_save'])

/**
 * These also write a separate file under their own rules. The file exists by
 * the time the binder change is decided, so a refusal has to say so.
 */
export const WRITES_FILE_BEFORE_APPROVAL: ReadonlySet<string> = new Set(['binder_add_cover', 'binder_export'])
