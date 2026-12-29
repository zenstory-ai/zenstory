import { ApiError } from "./apiClient";
import { translateError } from "./errorHandler";
import { reportFriction } from "./frictionReport";
import { getLocaleCode } from "./i18n-helpers";
import { countCharacters, truncateNovelText } from "./novelChapterSplit";

type Translate = (key: string, options?: Record<string, unknown>) => string;

// Keep in sync with apps/server/api/materials/constants.py (MAX_FILE_SIZE / MAX_TEXT_CHARACTERS).
export const MATERIALS_UPLOAD_MAX_BYTES = 20 * 1024 * 1024;
export const MATERIALS_UPLOAD_MAX_CHARACTERS = 500_000;

const UTF8_BOM = [0xef, 0xbb, 0xbf];
const UTF16_LE_BOM = [0xff, 0xfe];
const UTF16_BE_BOM = [0xfe, 0xff];

function hasPrefix(bytes: Uint8Array, prefix: number[]): boolean {
  return prefix.every((value, index) => bytes[index] === value);
}

function detectBomEncoding(bytes: Uint8Array): string | null {
  if (bytes.length >= UTF8_BOM.length && hasPrefix(bytes, UTF8_BOM)) {
    return "utf-8";
  }
  if (bytes.length >= UTF16_LE_BOM.length && hasPrefix(bytes, UTF16_LE_BOM)) {
    return "utf-16le";
  }
  if (bytes.length >= UTF16_BE_BOM.length && hasPrefix(bytes, UTF16_BE_BOM)) {
    return "utf-16be";
  }
  return null;
}

function decodeText(bytes: Uint8Array, encoding: string): string | null {
  try {
    return new TextDecoder(encoding, { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

async function readMaterialUploadText(file: File): Promise<string | null> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const bomEncoding = detectBomEncoding(bytes);
  if (bomEncoding) {
    return decodeText(bytes, bomEncoding);
  }

  for (const encoding of ["utf-8", "gb18030"]) {
    const decoded = decodeText(bytes, encoding);
    if (decoded !== null) {
      return decoded;
    }
  }

  return null;
}

function tooManyCharactersMessage(
  t: Translate,
  charCount: number,
  trial?: { chapters: number; limit: number },
): string {
  const localeCode = getLocaleCode();
  const counts = {
    wan: (charCount / 10_000).toFixed(1),
    chars: charCount.toLocaleString(localeCode),
  };
  return trial
    ? t("materials:uploadModal.errors.trialTooManyCharacters", {
        ...counts,
        chapters: trial.chapters,
        limit: trial.limit.toLocaleString(localeCode),
      })
    : t("materials:uploadModal.errors.tooManyCharactersCounted", counts);
}

/** How much of the picked book a free trial breaks down, for the note in the upload dialog. */
export interface MaterialTrialSelection {
  totalChapters: number;
  keptChapters: number;
}

export type PreparedMaterialUpload =
  | { error: string }
  | { error: null; trial: MaterialTrialSelection | null };

/**
 * Check a picked file before upload.
 *
 * With `trialMaxChapters` (free trial), only the first chapters count toward
 * the character limit, and the result says how many chapters the book has.
 * The file itself is always uploaded unchanged: the server decides between the
 * trial and a paid breakdown, cuts a trial book to its first chapters itself,
 * and records how long the whole book was.
 */
export async function prepareMaterialUpload(
  file: File,
  t: Translate,
  options: { trialMaxChapters?: number | null; trialMaxCharacters?: number | null } = {},
): Promise<PreparedMaterialUpload> {
  const trialMaxChapters = options.trialMaxChapters ?? null;
  const trialMaxCharacters = options.trialMaxCharacters ?? 0;
  const trial = trialMaxChapters !== null && trialMaxChapters > 0 && trialMaxCharacters > 0;

  if (!file.name.toLowerCase().endsWith(".txt")) {
    void reportFriction("material_upload", "ERR_FILE_TYPE_INVALID", file);
    return { error: t("materials:uploadModal.errors.invalidType") };
  }

  if (file.size > MATERIALS_UPLOAD_MAX_BYTES) {
    void reportFriction("material_upload", "ERR_FILE_TOO_LARGE", file, { limit: MATERIALS_UPLOAD_MAX_BYTES });
    return {
      error: trial
        ? t("materials:uploadModal.errors.trialTooLarge", { chapters: trialMaxChapters })
        : t("materials:uploadModal.errors.tooLarge"),
    };
  }

  try {
    const text = await readMaterialUploadText(file);
    if (text === null) {
      // The backend remains the source of truth for encodings the browser can't read.
      return { error: null, trial: null };
    }
    if (trial) {
      const kept = truncateNovelText(text, trialMaxChapters);
      const keptCharacters = countCharacters(kept.text);
      if (kept.totalChapters > 0 && keptCharacters > trialMaxCharacters) {
        void reportFriction("material_upload", "ERR_FILE_CONTENT_TOO_LONG", file, {
          count: keptCharacters,
          limit: trialMaxCharacters,
        });
        return {
          error: tooManyCharactersMessage(t, keptCharacters, {
            chapters: kept.keptChapters,
            limit: trialMaxCharacters,
          }),
        };
      }
      return {
        error: null,
        trial:
          kept.totalChapters > 0
            ? { totalChapters: kept.totalChapters, keptChapters: kept.keptChapters }
            : null,
      };
    }
    const characters = countCharacters(text);
    if (characters > MATERIALS_UPLOAD_MAX_CHARACTERS) {
      void reportFriction("material_upload", "ERR_FILE_CONTENT_TOO_LONG", file, {
        count: characters,
        limit: MATERIALS_UPLOAD_MAX_CHARACTERS,
      });
      return { error: tooManyCharactersMessage(t, characters) };
    }
  } catch {
    // Let the backend remain the source of truth if the browser cannot read the file.
  }

  return { error: null, trial: null };
}

export function resolveMaterialUploadErrorMessage(
  error: unknown,
  t: Translate,
  fallback: string,
): string {
  if (error instanceof ApiError) {
    if (error.errorCode === "ERR_FILE_CONTENT_TOO_LONG") {
      const charCount = error.details?.char_count;
      if (typeof charCount === "number") {
        const trialChapters = error.details?.trial_chapters;
        const limit = error.details?.limit;
        return tooManyCharactersMessage(
          t,
          charCount,
          typeof trialChapters === "number" && typeof limit === "number"
            ? { chapters: trialChapters, limit }
            : undefined,
        );
      }
      return t("materials:uploadModal.errors.tooManyCharacters");
    }
    if (error.errorCode === "ERR_FILE_TOO_LARGE") {
      return t("materials:uploadModal.errors.tooLarge");
    }
    if (error.errorCode === "ERR_FILE_TYPE_INVALID") {
      return t("materials:uploadModal.errors.invalidType");
    }
    if (error.errorCode) {
      const translated = translateError(error.errorCode);
      return translated && !translated.startsWith("ERR_") && !translated.startsWith("errors:")
        ? translated
        : fallback;
    }
    return error.message && !error.rawMessage.startsWith("API error:") && !error.message.startsWith("ERR_")
      ? error.message
      : fallback;
  }

  return error instanceof Error && error.message && !error.message.startsWith("ERR_")
    ? error.message
    : fallback;
}
