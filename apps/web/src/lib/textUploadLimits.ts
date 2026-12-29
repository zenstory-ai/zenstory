/**
 * Per-file limits of the two plain-text uploads into a project: manuscript import and
 * reference texts. Keep in sync with DRAFT_MAX_* and MATERIAL_MAX_* in apps/server/api/files.py.
 */
export const TEXT_UPLOAD_MAX_CHARS = 2_000_000;
export const TEXT_UPLOAD_MAX_MEGABYTES = 8;
export const TEXT_UPLOAD_MAX_BYTES = TEXT_UPLOAD_MAX_MEGABYTES * 1_000_000;
