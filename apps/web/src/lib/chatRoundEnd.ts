import type { TFunction } from "i18next";
import type { StreamRenderItem } from "../hooks/useChatStreaming";
import { getLocaleCode } from "./i18n-helpers";

/**
 * Items that are not output of their own: progress lines that only mean "working on it", and the
 * 「对话已压缩」 marker (the server saves no reply for a round that only compacted, so a bubble
 * holding just the marker would vanish on reload and hide the retry for the author's message).
 */
const TRANSIENT_ITEM_TYPES = new Set<StreamRenderItem["type"]>([
  "thinking_status", "context", "history_compaction",
]);

/**
 * Whether a round that ended early (error, dropped connection, stop) left anything worth a
 * bubble. A failed first message that only got as far as 「正在组装上下文…」 should not
 * leave an empty bubble next to the error card.
 */
export function hasSubstantiveDisplayItems(items: StreamRenderItem[]): boolean {
  return items.some((item) => {
    if (item.transient || TRANSIENT_ITEM_TYPES.has(item.type)) return false;
    if (item.type === "content" || item.type === "thinking_content") {
      return Boolean(item.content?.trim());
    }
    return true;
  });
}

/** How a stopped / interrupted round ended, as the server recorded it on the assistant message. */
export interface RoundStopOutcome {
  reason: 'user_stopped' | 'client_disconnected' | 'error' | 'incomplete' | 'completed';
  /** Counted toward the daily AI messages (false: refunded). */
  charged: boolean;
  /** Something was written into a file before it ended. */
  savedOutput: boolean;
  /** Titles of blank files this round created and the server removed. */
  removedFiles: string[];
  /**
   * Files this round wrote text into, in order (`stop_outcome.written_files`). `words` is the
   * editor word count of what this round wrote, null when unknown (an edit). Empty for older
   * messages and for writes the server cannot name (parallel chapters, deletions).
   */
  writtenFiles: RoundWrittenFile[];
  unwrittenFiles?: RoundWrittenFile[];
  /**
   * A normally completed round where the author asked for body text and no file was written
   * (`stop_outcome.no_file_changes`). It is the receipt to check the reply's「已修改」against.
   */
  noFileChanges?: boolean;
  /**
   * A step of this round was only written out as text and never ran (`stop_outcome.unexecuted_tool_text`):
   * the note says the round is unfinished without 「可以继续」; there is nothing to resume.
   */
  unexecutedToolText?: boolean;
}

export interface RoundWrittenFile {
  /** The file id, kept from the saved stop outcome so a receipt can open the file (absent live). */
  id?: string;
  title: string;
  words: number | null;
  /** Only some of the edits in one edit_file call landed (`partial: true`). */
  partial?: boolean;
}

/**
 * Reads `written_files` ([{id, title, words?}]) as the server sends it: in
 * `stop_outcome.written_files` after a refresh, and in the stopped round's `done` frame live.
 * `withIds` keeps each file's id (the saved outcome's receipt opens the files it names).
 */
export function parseWrittenFiles(raw: unknown, { withIds = false }: { withIds?: boolean } = {}): RoundWrittenFile[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    if (!item || typeof item !== 'object') return [];
    const { id, title, words, partial } = item as { id?: unknown; title?: unknown; words?: unknown; partial?: unknown };
    if (typeof title !== 'string' || !title) return [];
    return [{
      ...(withIds && typeof id === 'string' && id ? { id } : {}),
      title,
      words: typeof words === 'number' && Number.isFinite(words) ? words : null,
      ...(partial === true ? { partial: true } : {}),
    }];
  });
}

/**
 * The files named on an iteration_exhausted card that stopped with a file still waiting for its text
 * (empty_file_correction, a tool-turn stop that settled such files, or a whole-chapter rewrite that was
 * not saved): [{id, title}] as the server sends them, live as `unfinished_files` / `rolled_back_files` /
 * `unsaved_files`, saved as `unfinishedFiles` / `rolledBackFiles` / `unsavedFiles`. Only titles are kept;
 * absent lists stay absent.
 */
export function parseIterationExhaustedFiles(unfinished: unknown, rolledBack: unknown, unsaved: unknown): {
  unfinishedFiles?: string[];
  rolledBackFiles?: string[];
  unsavedFiles?: string[];
} {
  const titles = (raw: unknown) => parseWrittenFiles(raw).map((file) => file.title);
  return {
    ...(Array.isArray(unfinished) ? { unfinishedFiles: titles(unfinished) } : {}),
    ...(Array.isArray(rolledBack) ? { rolledBackFiles: titles(rolledBack) } : {}),
    ...(Array.isArray(unsaved) ? { unsavedFiles: titles(unsaved) } : {}),
  };
}

/** Extract non-empty file IDs from live `iteration_exhausted.rolled_back_files` entries. */
export function parseIterationExhaustedRolledBackIds(rolledBack: unknown): string[] {
  if (!Array.isArray(rolledBack)) return [];
  return rolledBack.flatMap((item) => {
    if (!item || typeof item !== 'object') return [];
    const { id } = item as { id?: unknown };
    return typeof id === 'string' && id.trim().length > 0 ? [id] : [];
  });
}

/**
 * Whether an iteration_exhausted card says the round stopped unfinished because a file never got its
 * text: a created file (empty_file_correction, or any card that names such files) or a whole-chapter
 * rewrite that was not saved (chapter_replacement_unsaved).
 */
export function exhaustionLeftFilesUnfinished(card: {
  layer?: string;
  unfinishedFiles?: string[];
  rolledBackFiles?: string[];
}): boolean {
  return card.layer === "empty_file_correction"
    || card.layer === "chapter_replacement_unsaved"
    || Boolean(card.unfinishedFiles?.length || card.rolledBackFiles?.length);
}

/**
 * Reads `message_metadata.stop_outcome` (written by the server after a stop / disconnect
 * settles; see agent/core/round_outcome.py). Returns null for every other message.
 */
export function parseRoundStopOutcome(metadata: unknown): RoundStopOutcome | null {
  let parsed: unknown = metadata;
  if (typeof metadata === 'string') {
    try {
      parsed = JSON.parse(metadata);
    } catch {
      return null;
    }
  }
  if (!parsed || typeof parsed !== 'object') return null;
  const outcome = (parsed as { stop_outcome?: unknown }).stop_outcome;
  if (!outcome || typeof outcome !== 'object') return null;
  const raw = outcome as Record<string, unknown>;
  if (!['user_stopped', 'client_disconnected', 'error', 'incomplete', 'completed'].includes(String(raw.reason))) return null;
  const unwrittenFiles = parseWrittenFiles(raw.unwritten_files);
  return {
    reason: raw.reason as RoundStopOutcome['reason'],
    charged: raw.charged !== false,
    savedOutput: raw.saved_output === true,
    removedFiles: Array.isArray(raw.removed_files)
      ? raw.removed_files.filter((title): title is string => typeof title === 'string' && Boolean(title))
      : [],
    writtenFiles: parseWrittenFiles(raw.written_files, { withIds: true }),
    ...(unwrittenFiles.length ? { unwrittenFiles } : {}),
    ...(raw.no_file_changes === true ? { noFileChanges: true } : {}),
    ...(raw.unexecuted_tool_text === true ? { unexecutedToolText: true } : {}),
  };
}

/** At most this many written files are named; the rest are counted. */
const NAMED_WRITTEN_FILES = 3;

/**
 * 「已保存《第2章》3,120 字、《人物》等 5 个文件」: the saved-files part of the stop note,
 * shared by the live stop note (ChatPanel) and the end-of-round line after a refresh
 * (RoundEndNote) so both say the same thing.
 */
function formatFileList(
  t: TFunction,
  files: RoundWrittenFile[],
  language: string | undefined,
): string {
  let numberFormat: Intl.NumberFormat;
  try {
    numberFormat = new Intl.NumberFormat(getLocaleCode(language));
  } catch {
    numberFormat = new Intl.NumberFormat();
  }
  const named = files.slice(0, NAMED_WRITTEN_FILES).map(({ title, words, partial }) => (
    partial
      ? t('chat:panel.roundSavedFilePartial', { defaultValue: '《{{title}}》（部分修改未生效）', title })
      : words
      ? t('chat:panel.roundSavedFileWords', {
        defaultValue: '《{{title}}》{{words}} 字',
        title,
        words: numberFormat.format(words),
      })
      : t('chat:panel.roundSavedFile', { defaultValue: '《{{title}}》', title })
  ));
  let list = named.join(t('chat:panel.roundSavedFilesJoiner', { defaultValue: '、' }));
  if (files.length > named.length) {
    list = t('chat:panel.roundSavedFilesMore', {
      defaultValue: '{{files}}等 {{total}} 个文件',
      files: list,
      total: files.length,
      rest: files.length - named.length,
    });
  }
  return list;
}

export function formatSavedFiles(t: TFunction, files: RoundWrittenFile[], language: string | undefined): string {
  return t('chat:panel.roundSavedFiles', { defaultValue: '已保存{{files}}', files: formatFileList(t, files, language) });
}

/** The same saved facts in a live error, an author stop and the persisted round. */
export function formatRoundDelivery(
  t: TFunction, written: RoundWrittenFile[], unwritten: RoundWrittenFile[], language: string | undefined,
): string {
  return [
    written.length ? formatSavedFiles(t, written, language) : null,
    unwritten.length ? t('chat:panel.roundUnwrittenFiles', {
      defaultValue: '未确认保存{{files}}', files: formatFileList(t, unwritten.map(file => ({ ...file, words: null })), language),
    }) : null,
  ].filter(Boolean).join(' · ');
}
