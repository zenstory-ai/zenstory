/**
 * @fileoverview Thinking Content Component
 * @module components/ThinkingContent
 *
 * Displays AI reasoning process (thinking) in a collapsible panel.
 * Shows the model's intermediate reasoning steps before producing
 * the final response, helping users understand the AI's thought process.
 *
 * Features:
 * - Collapsible with expand/collapse toggle; collapsed by default
 * - Animated dots when streaming (indicates active thinking), also while collapsed
 * - Markdown rendering with GFM support (tables, lists, code blocks)
 * - Returns null when content is empty
 * - Only the author's own toggle is remembered in localStorage
 * - Internal tool/agent names, ids, control markers and raw file tags are
 *   cleaned for display (see lib/thinkingDisplay); stored reasoning is untouched
 * - i18n support (English/Chinese labels)
 *
 * @example
 * // Basic usage with static content
 * <ThinkingContent content="Analyzing the request..." />
 *
 * @example
 * // Streaming mode with animated dots
 * <ThinkingContent
 *   content="Let me think about this..."
 *   isStreaming={true}
 * />
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, Loader2 } from "lucide-react";
import { LazyMarkdown } from "./LazyMarkdown";
import { AnimatedCollapse } from "./ui/AnimatedCollapse";
import { sanitizeThinkingForDisplay } from "../lib/thinkingDisplay";
import {
  fetchMessageThinkingBlocks,
  getCachedMessageThinkingBlocks,
  type ChatMessageThinkingBlock,
} from "../lib/chatApi";

/**
 * Props for the ThinkingContent component.
 *
 * @interface ThinkingContentProps
 */
interface ThinkingContentProps {
  /**
   * The thinking/reasoning content to display.
   * Rendered as Markdown with GFM support.
   * If empty or whitespace-only and `hasContent` is not true, the component returns null.
   */
  content: string;

  /**
   * Whether the AI is currently streaming thinking content.
   * When true, shows animated dots next to the "Thinking" label.
   * @default false
   */
  isStreaming?: boolean;

  /**
   * True when historical thinking content was omitted from initial history load
   * (`include_thinking=false`) and should be fetched lazily on expand.
   */
  hasContent?: boolean;

  /** Optional character count reported by backend `char_count`. */
  thinkingCharCount?: number;

  /** Backend message ID used to fetch lazy thinking blocks on expand. */
  messageId?: string;

  /** 0-based index of this thinking block within the assistant message. */
  blockIndex?: number;

  /** Optional block ID for matching backend thinking_blocks entries. */
  blockId?: string;
}

function resolveThinkingBlockContent(
  blocks: ChatMessageThinkingBlock[],
  blockIndex?: number,
  blockId?: string,
): string {
  if (blocks.length === 0) return "";
  if (blockId) {
    const byId = blocks.find((b) => b.id && b.id === blockId);
    if (byId) return byId.content;
  }
  if (typeof blockIndex === "number") {
    const byIndex = blocks.find((b) => b.index === blockIndex);
    if (byIndex) return byIndex.content;
    if (blockIndex >= 0 && blockIndex < blocks.length) {
      return blocks[blockIndex].content;
    }
  }
  if (blocks.length === 1) return blocks[0].content;
  return blocks.map((b) => b.content).filter(Boolean).join("\n\n");
}

/**
 * localStorage key for the author's explicit expand/collapse choice.
 *
 * `_v2` deliberately ignores the old `zenstory_thinking_expanded` key: the old
 * component wrote "true" on every mount, so a stored "true" there does not mean
 * the author ever chose to expand the panel.
 * @constant {string}
 */
const STORAGE_KEY = "zenstory_thinking_expanded_v2";

const readStoredExpanded = (): boolean => {
  try {
    return localStorage.getItem(STORAGE_KEY) === "true";
  } catch {
    return false;
  }
};

const PREVIEW_MAX_CLAUSE_TARGET = 48;
/** Bounded tail window sanitized while collapsed so 200k-char reasoning streams stay O(1) per flush. */
const COLLAPSED_TAIL_WINDOW = 2000;

/**
 * Slices a line-aligned tail window from long reasoning text so collapsed-state
 * sanitization never bisects a `<file>` tag, UUID, or control marker mid-line.
 */
function sliceCollapsedTail(raw: string): string {
  if (raw.length <= COLLAPSED_TAIL_WINDOW) return raw;
  const start = raw.length - COLLAPSED_TAIL_WINDOW;
  const newlineIdx = raw.indexOf("\n", start);
  if (newlineIdx !== -1 && newlineIdx + 1 < raw.length) {
    return raw.slice(newlineIdx + 1);
  }
  return raw.slice(start);
}
const CODE_FENCE_LINE = /^\s*```/;
const HORIZONTAL_RULE_LINE = /^\s*[-*_]{3,}\s*$/;
const PUNCTUATION_ONLY = /^[\s.,;:!?。，；：！？…·\-—–()（）【】[\]「」『』“”‘’"']+$/;
const HAN_CHAR_RE = /\p{Script=Han}/gu;
const KANA_CHAR_RE = /[\u3040-\u30ff]/;
const LETTER_CHAR_RE = /\p{L}/gu;

/**
 * Detects when a collapsed single-line reasoning preview is predominantly Chinese
 * characters (e.g. model internal CJK reasoning), so non-Chinese UI readers see a
 * clean localized status line instead of scrolling unreadable Chinese fragments.
 * When `allowJapaneseKana` is true (Japanese UI), lines containing Hiragana or
 * Katakana are preserved as Japanese rather than suppressed as Chinese.
 */
function isCjkHeavyPreview(preview: string, allowJapaneseKana = false): boolean {
  if (!preview) return false;
  if (allowJapaneseKana && KANA_CHAR_RE.test(preview)) return false;
  const hanCount = (preview.match(HAN_CHAR_RE) || []).length;
  if (hanCount < 3) return false;
  const letterCount = (preview.match(LETTER_CHAR_RE) || []).length;
  return letterCount > 0 && hanCount / letterCount >= 0.3;
}

/**
 * Strips block/inline markdown syntax from a single reasoning line so it reads
 * cleanly inside a one-line collapsed preview.
 */
function stripInlineMarkdownForPreview(line: string): string {
  return line
    .replace(/^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)、]\s*)+/, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/_([^_]+)_/g, "$1")
    .replace(/~~([^~]+)~~/g, "$1")
    .replace(/^[*_~`#]+|[*_~`#]+$/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Extracts a subtle single-line rolling preview of the latest non-empty
 * sentence or clause from sanitized reasoning text while streaming.
 */
function extractThinkingPreview(displayContent: string): string {
  if (!displayContent) return "";

  const lines = displayContent.split(/\r?\n/);
  let latestLine = "";
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const raw = lines[i];
    if (CODE_FENCE_LINE.test(raw) || HORIZONTAL_RULE_LINE.test(raw)) continue;
    const cleaned = stripInlineMarkdownForPreview(raw);
    if (cleaned && !PUNCTUATION_ONLY.test(cleaned)) {
      latestLine = cleaned;
      break;
    }
  }
  if (!latestLine) return "";

  const sentences = latestLine
    .split(/(?<=[。！？!?；;])|(?<=[.])\s+/)
    .map((part) => part.trim())
    .filter((part) => part.length > 0 && !PUNCTUATION_ONLY.test(part));

  if (sentences.length === 0) return latestLine;

  let candidate = sentences[sentences.length - 1];
  // Avoid flashing a 1-character fragment right after a period while streaming token-by-token.
  if (candidate.length < 2 && sentences.length >= 2) {
    candidate = sentences[sentences.length - 2];
  }

  if (candidate.length > PREVIEW_MAX_CLAUSE_TARGET) {
    const clauses = candidate
      .split(/(?<=[，,：:])/)
      .map((part) => part.trim())
      .filter((part) => part.length > 0 && !PUNCTUATION_ONLY.test(part));
    if (clauses.length > 1) {
      let rolling = clauses[clauses.length - 1];
      if (rolling.length < 2 && clauses.length >= 2) {
        rolling = clauses[clauses.length - 2];
      } else {
        for (let i = clauses.length - 2; i >= 0; i -= 1) {
          const next = `${clauses[i]}${rolling}`;
          if (next.length > PREVIEW_MAX_CLAUSE_TARGET) break;
          rolling = next;
        }
      }
      return rolling;
    }
  }

  return candidate;
}

/**
 * Renders a collapsible panel displaying AI thinking/reasoning content.
 *
 * - **Empty state**: Returns null if the cleaned content is empty
 * - **Expand/collapse**: Collapsed by default; only a click persists the choice
 * - **Streaming indicator**: Shows animated dots when isStreaming is true
 * - **Markdown rendering**: Uses ReactMarkdown with GFM support
 *
 * @param {ThinkingContentProps} props - Component props
 * @param {string} props.content - The thinking content to display (Markdown)
 * @param {boolean} [props.isStreaming=false] - Whether AI is actively thinking
 * @returns {React.ReactElement | null} The thinking panel, or null if empty
 */
export function ThinkingContent({
  content,
  isStreaming = false,
  hasContent = false,
  thinkingCharCount: _thinkingCharCount,
  messageId,
  blockIndex,
  blockId,
}: ThinkingContentProps) {
  const { t, i18n } = useTranslation(['chat', 'common']);

  const initialCachedContent = useMemo(() => {
    if (content || !hasContent || !messageId) return "";
    const cached = getCachedMessageThinkingBlocks(messageId);
    return cached ? resolveThinkingBlockContent(cached, blockIndex, blockId) : "";
  }, [content, hasContent, messageId, blockIndex, blockId]);

  const [lazyContent, setLazyContent] = useState<string>(initialCachedContent);
  const [lazyLoading, setLazyLoading] = useState(false);
  const [lazyError, setLazyError] = useState(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const effectiveRawContent = content || lazyContent || initialCachedContent;
  const isLazyDeferred = !effectiveRawContent && Boolean(hasContent) && !isStreaming;

  // Collapsed unless the author previously chose to expand it.
  // Historical lazy-deferred blocks always start collapsed so loading 50 rows never triggers eager fetches.
  // Note: Hooks must be called unconditionally before any early returns
  const [isExpanded, setIsExpanded] = useState(() => (isLazyDeferred ? false : readStoredExpanded()));
  // Snapshot of the last expanded text so AnimatedCollapse's 160ms close transition
  // does not flash blank before unmounting.
  const [closingDisplayContent, setClosingDisplayContent] = useState("");

  const rawContent = effectiveRawContent;

  const loadLazyThinking = useCallback(async () => {
    if (!messageId) return;
    setLazyLoading(true);
    setLazyError(false);
    try {
      const blocks = await fetchMessageThinkingBlocks(messageId);
      if (!mountedRef.current) return;
      const resolved = resolveThinkingBlockContent(blocks, blockIndex, blockId);
      setLazyContent(resolved);
    } catch {
      if (!mountedRef.current) return;
      setLazyError(true);
    } finally {
      if (mountedRef.current) {
        setLazyLoading(false);
      }
    }
  }, [messageId, blockIndex, blockId]);

  // When collapsed, sanitize only a bounded line-aligned tail window (O(1) on 200k+ streams).
  // Full sanitization runs only when expanded, or as a fallback if the tail sanitized empty on long text.
  const collapsedTailDisplay = useMemo(() => {
    if (isExpanded) return "";
    return sanitizeThinkingForDisplay(sliceCollapsedTail(rawContent), (key) => t(key));
  }, [isExpanded, rawContent, t]);

  const fullDisplayContent = useMemo(() => {
    if (!isExpanded) return "";
    return sanitizeThinkingForDisplay(rawContent, (key) => t(key));
  }, [isExpanded, rawContent, t]);

  // Persist only explicit toggles; mounting never writes, so the default stays collapsed.
  const handleToggle = useCallback(() => {
    const nextExpanded = !isExpanded;
    if (isExpanded) {
      setClosingDisplayContent(fullDisplayContent);
    }
    setIsExpanded(nextExpanded);
    try {
      localStorage.setItem(STORAGE_KEY, String(nextExpanded));
    } catch {
      // Ignore localStorage errors
    }
    if (nextExpanded && !rawContent && hasContent && messageId && !lazyLoading) {
      void loadLazyThinking();
    }
  }, [isExpanded, fullDisplayContent, rawContent, hasContent, messageId, lazyLoading, loadLazyThinking]);

  const hasDisplayableContent = useMemo(() => {
    if (hasContent && !rawContent) {
      return true;
    }
    if (isExpanded) {
      return fullDisplayContent.trim().length > 0;
    }
    if (collapsedTailDisplay.trim().length > 0) {
      return true;
    }
    if (rawContent.length > COLLAPSED_TAIL_WINDOW) {
      return sanitizeThinkingForDisplay(rawContent, (key) => t(key)).trim().length > 0;
    }
    return false;
  }, [hasContent, rawContent, isExpanded, fullDisplayContent, collapsedTailDisplay, t]);

  const activeLanguage = (i18n?.resolvedLanguage || i18n?.language || "").trim().toLowerCase();
  const isNonChineseUi = Boolean(activeLanguage) && !activeLanguage.startsWith("zh");
  const isJapaneseUi = activeLanguage.startsWith("ja");

  const livePreview = useMemo(() => {
    if (!isStreaming || isExpanded) return "";
    const extracted = extractThinkingPreview(collapsedTailDisplay);
    if (!extracted) return "";
    if (isNonChineseUi && isCjkHeavyPreview(extracted, isJapaneseUi)) {
      return t("chat:thinking.reasoningInProgress");
    }
    return extracted;
  }, [isStreaming, isExpanded, collapsedTailDisplay, isNonChineseUi, isJapaneseUi, t]);

  // Return null if nothing is left to show
  if (!hasDisplayableContent) {
    return null;
  }

  const expandedMarkdownContent = isExpanded ? fullDisplayContent : closingDisplayContent;

  return (
    <div className="max-w-full">
      {/* Header - whisper-quiet borderless inline disclosure matching ReadOnlyToolGroup */}
      <button
        type="button"
        onClick={handleToggle}
        aria-expanded={isExpanded}
        className="inline-flex max-w-full min-h-11 md:min-h-7 items-center gap-1.5 rounded-lg px-2 py-1 text-left text-xs text-[hsl(var(--text-tertiary))] hover:bg-[hsl(var(--bg-tertiary)/0.75)] hover:text-[hsl(var(--text-primary))] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[hsl(var(--accent-primary))]"
        aria-label={isExpanded
          ? t('chat:thinking.collapse', '收起思考过程')
          : t('chat:thinking.expand', '展开思考过程')}
      >
        <span className="shrink-0 font-medium">
          {t('chat:thinking.title')}
        </span>
        {isStreaming && (
          <div className="flex items-center gap-0.5 shrink-0" aria-hidden="true">
            <span className="w-1 h-1 bg-[hsl(var(--text-tertiary))] rounded-full animate-pulse motion-reduce:animate-none"></span>
            <span className="w-1 h-1 bg-[hsl(var(--text-tertiary))] rounded-full animate-pulse motion-reduce:animate-none" style={{ animationDelay: "0.2s" }}></span>
            <span className="w-1 h-1 bg-[hsl(var(--text-tertiary))] rounded-full animate-pulse motion-reduce:animate-none" style={{ animationDelay: "0.4s" }}></span>
          </div>
        )}
        {livePreview && (
          <>
            <span aria-hidden="true" className="shrink-0 text-[hsl(var(--text-tertiary))]">
              ·
            </span>
            <span
              data-testid="thinking-live-preview"
              className="min-w-0 truncate font-normal text-[hsl(var(--text-tertiary))]"
            >
              {livePreview}
            </span>
          </>
        )}
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={`shrink-0 opacity-75 motion-chevron ${
            isExpanded ? "rotate-180" : ""
          }`}
        />
      </button>

      {/* Content */}
      <AnimatedCollapse open={isExpanded} fast>
        <div className="mt-1.5 pl-3 border-l border-[hsl(var(--separator-color))] py-0.5">
          {lazyLoading ? (
            <div
              data-testid="thinking-lazy-loading"
              className="inline-flex items-center gap-1.5 py-1 text-xs text-[hsl(var(--text-tertiary))]"
            >
              <Loader2 size={12} aria-hidden="true" className="shrink-0 animate-spin motion-reduce:animate-none" />
              <span>{t('common:loading')}</span>
            </div>
          ) : lazyError ? (
            <div
              data-testid="thinking-lazy-error"
              className="inline-flex items-center gap-2 py-1 text-xs text-[hsl(var(--text-secondary))]"
            >
              <span>{t('common:error')}</span>
              {messageId && (
                <button
                  type="button"
                  onClick={() => { void loadLazyThinking(); }}
                  className="text-[hsl(var(--accent-primary))] hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[hsl(var(--accent-primary))] rounded px-1"
                >
                  {t('common:retry')}
                </button>
              )}
            </div>
          ) : (
            <div className="prose prose-xs max-w-none text-[hsl(var(--text-secondary))]">
              <LazyMarkdown>{expandedMarkdownContent}</LazyMarkdown>
            </div>
          )}
        </div>
      </AnimatedCollapse>
    </div>
  );
}

export default ThinkingContent;
