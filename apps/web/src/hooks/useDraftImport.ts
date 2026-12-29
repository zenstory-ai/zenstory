import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { fileApi } from "../lib/api";
import { logger } from "../lib/logger";
import { toast } from "../lib/toast";
import { trackEvent } from "../lib/analytics";
import { reportFriction, reportUploadFailure } from "../lib/frictionReport";
import { getLocaleCode } from "../lib/i18n-helpers";
import { TEXT_UPLOAD_MAX_BYTES, TEXT_UPLOAD_MAX_MEGABYTES } from "../lib/textUploadLimits";
import { chineseNumber } from "../lib/novelChapterSplit";
import type { DraftLimitError } from "../lib/apiModules/fileApi";
import type { File as ProjectFile } from "../types";

/** What the draft upload accepts (the server splits each file by chapter headings). */
export const DRAFT_IMPORT_ACCEPT = ".txt,.md";

const NAME_NUMBERS_RE =
  /第\s*([零〇一二两兩三四五六七八九十百千0-9０-９]+)\s*[卷巻部篇册冊集章回]|[卷巻]\s*([零〇一二两兩三四五六七八九十百千0-9０-９]+)|([0-9]+)/gu;

/**
 * Volumes picked together, in volume order: each file continues the chapter numbers of the one
 * before, and a file dialog lists 第三卷 before 第二卷. All numbers in a name count, from the left
 * ("2024稿 第一部 第三卷"). Names without a number stay where they were picked.
 */
export function inVolumeOrder(files: readonly globalThis.File[]): globalThis.File[] {
  const numbered = files.map((file) => {
    const matches = [...file.name.replace(/\.[^.]*$/, "").matchAll(NAME_NUMBERS_RE)];
    return { file, numbers: matches.map((match) => Number(chineseNumber(match[1] ?? match[2] ?? match[3]))) };
  });
  const sorted = numbered
    .filter(({ numbers }) => numbers.length > 0)
    .sort((a, b) => compareNumbers(a.numbers, b.numbers));
  let next = 0;
  return numbered.map((item) => (item.numbers.length > 0 ? sorted[next++] : item).file);
}

function compareNumbers(a: readonly number[], b: readonly number[]): number {
  const differs = a.findIndex((number, index) => index < b.length && number !== b[index]);
  return differs < 0 ? a.length - b.length : a[differs] - b[differs];
}

export interface DraftImportResult {
  /** Chapters created before the batch ended (all of them, or those before a failure or unmount). */
  files: ProjectFile[];
  /** An upload failed; its error was shown as a toast. */
  failed: boolean;
}

/**
 * Import an author's manuscript files into a project's draft folder: the file tree's 「+」,
 * the editor's empty state and the dashboard all use this. Uploading never calls a model.
 * Files go up one at a time; leaving the page stops the batch after the current file (no
 * toasts then). Whatever was created is always returned so the caller can show it.
 */
export function useDraftImport() {
  const { t } = useTranslation(["editor", "errors"]);
  const [isImporting, setIsImporting] = useState(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const importFiles = useCallback(async (
    projectId: string,
    files: FileList | readonly globalThis.File[],
    entry: string,
  ): Promise<DraftImportResult> => {
    const list = inVolumeOrder(Array.from(files));
    const created: ProjectFile[] = [];
    if (list.length === 0) return { files: created, failed: false };
    setIsImporting(true);

    const errorCodeMap: Record<string, string> = {
      ERR_FILE_TOO_LARGE: t("editor:fileTree.errorFileTooLarge", { limit: TEXT_UPLOAD_MAX_MEGABYTES }),
      ERR_FILE_TYPE_INVALID: t("editor:fileTree.errorFileTypeInvalid"),
      ERR_FILE_CONTENT_TOO_LONG: t("editor:fileTree.errorFileContentTooLong"),
      ERR_FILE_ENCODING_UNSUPPORTED: t("errors:ERR_FILE_ENCODING_UNSUPPORTED"),
      ERR_VALIDATION_ERROR: t("editor:fileTree.errorValidation"),
    };
    const translateError = (raw: string) => {
      for (const [code, msg] of Object.entries(errorCodeMap)) {
        if (raw.includes(code)) {
          const fileName = raw.split(":")[0]?.trim();
          return fileName ? `${fileName}: ${msg}` : msg;
        }
      }
      return raw;
    };
    /** With the counts, the author sees how far over the file is and what to do about it. */
    const describeLimitError = ({ filename, code, count, limit }: DraftLimitError) => {
      const localeCode = getLocaleCode();
      const counted = count.toLocaleString(localeCode);
      const max = limit.toLocaleString(localeCode);
      if (code === "ERR_FILE_CONTENT_TOO_LONG") {
        return `${filename}: ${t("editor:fileTree.importTooLong", { chars: counted, limit: max })}`;
      }
      if (code === "ERR_FILE_CHAPTER_TOO_LONG") {
        return `${filename}: ${t("editor:fileTree.importChapterTooLong", { chars: counted, limit: max })}`;
      }
      if (code === "ERR_FILE_TOO_MANY_CHAPTERS") {
        return `${filename}: ${t("editor:fileTree.importTooManyChapters", { chapters: counted, limit: max })}`;
      }
      return null;
    };

    const allErrors: string[] = [];
    try {
      let chapters = 0;
      let renumbered = 0;
      for (const file of list) {
        if (!mountedRef.current) return { files: created, failed: false };
        if (file.size > TEXT_UPLOAD_MAX_BYTES) {
          allErrors.push(`${file.name}: ${errorCodeMap.ERR_FILE_TOO_LARGE}`);
          void reportFriction("draft_import", "ERR_FILE_TOO_LARGE", file, { limit: TEXT_UPLOAD_MAX_BYTES });
          continue;
        }
        const result = await fileApi.uploadDraft(projectId, file).catch((error: unknown) => {
          void reportUploadFailure("draft_import", error, file);
          throw error;
        });
        created.push(...(result.files ?? []));
        chapters += result.total ?? result.files?.length ?? 0;
        renumbered += result.renumbered ?? 0;
        // One file per request, so its limit error (if any) explains its only error line.
        const limitMessages = (result.limit_errors ?? []).map(describeLimitError).filter((message) => message !== null);
        if (limitMessages.length > 0) allErrors.push(...limitMessages);
        else if (result.errors?.length) allErrors.push(...result.errors.map(translateError));
      }
      if (!mountedRef.current) return { files: created, failed: false };
      if (allErrors.length > 0) toast.error(allErrors.join("\n"), { long: true });
      if (chapters > 0) {
        const imported = t("editor:fileTree.draftUploadSuccess", { count: chapters });
        if (renumbered > 0) toast.success(`${imported}\n${t("editor:fileTree.importRenumbered")}`, { long: true });
        else toast.success(imported);
      } else if (allErrors.length === 0) {
        toast.info(t("editor:fileTree.draftUploadEmpty"));
      }
      trackEvent("draft_imported", { project_id: projectId, entry, file_count: list.length, chapter_count: chapters });
      return { files: created, failed: false };
    } catch (error) {
      logger.error("Failed to upload draft:", error);
      if (mountedRef.current) {
        const message = error instanceof Error ? error.message : t("editor:fileTree.uploadFailed");
        if (allErrors.length > 0) toast.error([...allErrors, message].join("\n"), { long: true });
        else toast.error(message);
      }
      return { files: created, failed: true };
    } finally {
      if (mountedRef.current) setIsImporting(false);
    }
  }, [t]);

  return { importFiles, isImporting };
}
