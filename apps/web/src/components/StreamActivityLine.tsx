import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2 } from "lucide-react";
import { normalizeStreamStatusText, type BodyWriteSnapshot } from "../lib/agentRoundProgress";
import { getLocaleCode } from "../lib/i18n-helpers";

/** After this long without the round finishing, reassure the author that long text takes time. */
export const LONG_WAIT_HINT_AFTER_S = 20;
/** After this long still thinking with no visible prose, advance the calm phase label. */
export const LONG_THINKING_DRAFTING_AFTER_S = 45;

/**
 * One quiet line under the chat while a round runs: how long it has been, plus a
 * reassurance once it gets long (authors used to stop rounds that looked stuck).
 * What the agent is doing is already shown by the step chips above, except while a file gets
 * its text (`bodyWrite`, read on each tick from the round's own events, which also covers an
 * empty-file correction rerun) or when thinking runs 20s+ with 0 visible prose (`isThinking`).
 * A live status (`statusText`, e.g. tool-argument preparation) is already the active pill right
 * above, so this line does not repeat it; it only keeps the thinking phase label from competing
 * with that pill. Ticks on its own so the chat panel does not re-render every second.
 */
export const StreamActivityLine: React.FC<{
  startedAt: number | null;
  isMobile?: boolean;
  bodyWrite?: () => BodyWriteSnapshot | null;
  /** Live transient status text (or tick-polled getter), e.g. tool-argument preparation progress. */
  statusText?: string | (() => string | null) | null;
  /** True while the round is still in its thinking phase with 0 visible prose so far. */
  isThinking?: boolean | (() => boolean);
}> = ({ startedAt, isMobile = false, bodyWrite, statusText, isThinking = false }) => {
  const { t, i18n } = useTranslation(["chat"]);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  if (startedAt === null) return null;
  const seconds = Math.max(0, Math.floor((now - startedAt) / 1000));
  const writing = bodyWrite?.() ?? null;
  const rawStatus = typeof statusText === "function" ? statusText() : statusText;
  const liveStatus = normalizeStreamStatusText(rawStatus);
  const thinkingWithoutProse = typeof isThinking === "function" ? isThinking() : Boolean(isThinking);
  let stage: string | null = null;
  if (writing) {
    let numberFormat: Intl.NumberFormat;
    try {
      numberFormat = new Intl.NumberFormat(getLocaleCode(i18n?.language));
    } catch {
      numberFormat = new Intl.NumberFormat();
    }
    stage = writing.words > 0
      ? t("chat:activity.writingBodyWords", { title: writing.title, count: writing.words, words: numberFormat.format(writing.words) })
      : t("chat:activity.preparingBody", { title: writing.title });
  } else if (liveStatus) {
    // The same text is the active status pill above; repeating it here read as a duplicate.
    stage = null;
  } else if (thinkingWithoutProse && seconds >= LONG_WAIT_HINT_AFTER_S) {
    stage = seconds >= LONG_THINKING_DRAFTING_AFTER_S
      ? t("chat:activity.thinkingDrafting")
      : t("chat:activity.thinkingPlanning");
  }

  return (
    <div
      data-testid="stream-activity-line"
      className="mt-2 flex flex-wrap items-center gap-x-1.5 text-xs text-[hsl(var(--text-secondary))]"
    >
      <Loader2 size={12} aria-hidden="true" className="animate-spin motion-reduce:animate-none shrink-0" />
      {stage && (
        <>
          <span data-testid="stream-activity-stage" aria-hidden="true" className="min-w-0 break-words tabular-nums">
            {stage}
          </span>
          <span aria-hidden="true">·</span>
        </>
      )}
      <span aria-hidden="true" className="tabular-nums">
        {stage ? t("chat:activity.seconds", { seconds }) : t("chat:activity.elapsed", { seconds })}
      </span>
      {seconds >= LONG_WAIT_HINT_AFTER_S && (
        // Phones: switching apps can drop the stream. The live view does not resume, and the
        // round itself only keeps running on a server that supports it.
        <span role="status" aria-live="polite">{t(isMobile ? "chat:activity.longWaitHintMobile" : "chat:activity.longWaitHint")}</span>
      )}
    </div>
  );
};
