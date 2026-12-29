/**
 * Refusals only the page knows about (`POST /api/v1/friction/events`): a file stopped before
 * any request, or an upload that ended without an API answer. The server records every
 * refusal it answers itself, so an error carrying an API error code is never reported here.
 *
 * Enums and integers only, never a file name. Every failure is silent: these calls must
 * never affect the upload they observe.
 */
import { api, ApiError } from "./apiClient";

export type FrictionSurface = "draft_import" | "reference_upload" | "material_upload";

type FrictionCode =
  | "ERR_FILE_TOO_LARGE"
  | "ERR_FILE_TYPE_INVALID"
  | "ERR_FILE_CONTENT_TOO_LONG"
  | "UPLOAD_NETWORK_FAILED"
  | "UPLOAD_GATEWAY_FAILED";

// Keep in sync with FrictionExtension in apps/server/services/features/friction_service.py.
const KNOWN_EXTENSIONS = new Set([
  "txt", "md", "doc", "docx", "wps", "rtf", "odt", "pdf", "epub", "mobi", "azw3",
  "html", "zip", "rar", "7z", "csv", "xls", "xlsx", "json",
]);

function fileExtension(name: string): string {
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) return "none";
  const extension = name.slice(dot + 1).toLowerCase();
  return KNOWN_EXTENSIONS.has(extension) ? extension : "other";
}

/** Report a refusal of `file`; resolves when settled and never rejects. */
export async function reportFriction(
  surface: FrictionSurface,
  code: FrictionCode,
  file: globalThis.File,
  numbers: { count?: number; limit?: number; http_status?: number } = {},
): Promise<void> {
  try {
    await api.post("/api/v1/friction/events", {
      surface,
      code,
      extension: fileExtension(file.name),
      bytes: file.size,
      ...numbers,
    });
  } catch {
    // Nothing to tell the author: the upload's own message is already shown.
  }
}

/** Report a failed upload request, unless the API answered it (the server recorded that one). */
export async function reportUploadFailure(
  surface: FrictionSurface,
  error: unknown,
  file: globalThis.File,
): Promise<void> {
  if (error instanceof ApiError) {
    const answeredByGateway = !error.errorCode && (error.status === 413 || error.status >= 500);
    if (answeredByGateway) {
      await reportFriction(surface, "UPLOAD_GATEWAY_FAILED", file, { http_status: error.status });
    }
  } else if (error instanceof TypeError) {
    // fetch() rejects with a TypeError when the request got no answer at all.
    await reportFriction(surface, "UPLOAD_NETWORK_FAILED", file);
  }
}
