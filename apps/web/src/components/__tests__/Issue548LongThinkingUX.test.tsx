/**
 * Regression tests for GitHub Issue #548:
 * - Output-truncated error copy (zh/en) retains root cause and offers non-auto-sending draft buttons
 * - Zero-write wall_clock IterationExhaustedCard omits "已写好的内容均已保存"
 * - Collapsed ThinkingContent sanitizes only a line-aligned bounded tail (O(1) on 200k+ chars)
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import zhErrors from "../../../public/locales/zh/errors.json";
import enErrors from "../../../public/locales/en/errors.json";
import zhChat from "../../../public/locales/zh/chat.json";
import enChat from "../../../public/locales/en/chat.json";
import * as thinkingDisplay from "../../lib/thinkingDisplay";
import { ThinkingContent } from "../ThinkingContent";
import { ChatStreamErrorCard } from "../chat/ChatStatusBanners";
import { IterationExhaustedCard } from "../chat/WorkflowStatusCards";

vi.mock("../../contexts/MobileLayoutContext", () => ({
  useMobileLayout: () => ({ isMobile: false }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: { ns?: string; defaultValue?: string }) => {
      const normalized = key.includes(":") ? key : `${opts?.ns ?? "chat"}:${key}`;
      const [ns, path] = normalized.split(":");
      const table: Record<string, unknown> = ns === "chat" ? zhChat : {};
      const resolved = path.split(".").reduce<unknown>((acc, seg) => {
        if (acc && typeof acc === "object" && seg in (acc as Record<string, unknown>)) {
          return (acc as Record<string, unknown>)[seg];
        }
        return undefined;
      }, table);
      if (typeof resolved === "string") return resolved;
      return opts?.defaultValue ?? key;
    },
    i18n: { resolvedLanguage: "zh", language: "zh" },
  }),
}));

describe("Issue #548: Long-thinking interruption UX & collapsed performance", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("includes output-limit root cause in zh and en errors.json", () => {
    expect(zhErrors.ERR_AGENT_OUTPUT_TRUNCATED).toContain("思考阶段达到单次输出上限");
    expect(zhErrors.ERR_AGENT_OUTPUT_REPEATEDLY_TRUNCATED).toContain("思考阶段达到单次输出上限");
    expect(enErrors.ERR_AGENT_OUTPUT_TRUNCATED).toContain("single-output limit while thinking");
    expect(enErrors.ERR_AGENT_OUTPUT_REPEATEDLY_TRUNCATED).toContain("single-output limit while thinking");
  });

  it("shows non-auto-sending draft buttons on ERR_AGENT_OUTPUT_TRUNCATED and swaps priority on repeated truncation", () => {
    const onQuickDraft = vi.fn();
    const { rerender } = render(
      <ChatStreamErrorCard
        error={zhErrors.ERR_AGENT_OUTPUT_TRUNCATED}
        errorCode="ERR_AGENT_OUTPUT_TRUNCATED"
        isAiQuotaLimit={false}
        isNetworkQuotaLimit={false}
        aiSendBlocked={false}
        canRetry={false}
        isMobile={false}
        onRetry={vi.fn()}
        onQuickDraftAction={onQuickDraft}
        onOpenUpgradeModal={vi.fn()}
      />,
    );

    const continueBtn = screen.getByRole("button", { name: "继续完成" });
    const splitBtn = screen.getByRole("button", { name: "拆成小步骤" });
    fireEvent.click(continueBtn);
    fireEvent.click(splitBtn);
    expect(onQuickDraft).toHaveBeenNthCalledWith(1, "continue");
    expect(onQuickDraft).toHaveBeenNthCalledWith(2, "split");

    // Repeated truncation puts "拆成小步骤" first as primary CTA
    rerender(
      <ChatStreamErrorCard
        error={zhErrors.ERR_AGENT_OUTPUT_REPEATEDLY_TRUNCATED}
        errorCode="ERR_AGENT_OUTPUT_REPEATEDLY_TRUNCATED"
        isAiQuotaLimit={false}
        isNetworkQuotaLimit={false}
        aiSendBlocked={false}
        canRetry={false}
        isMobile={false}
        onRetry={vi.fn()}
        onQuickDraftAction={onQuickDraft}
        onOpenUpgradeModal={vi.fn()}
      />,
    );
    const buttons = screen.getAllByRole("button");
    expect(buttons[0]).toHaveTextContent("拆成小步骤");
    expect(buttons[1]).toHaveTextContent("继续完成");

    // Hidden when sending is blocked by quota
    rerender(
      <ChatStreamErrorCard
        error={zhErrors.ERR_AGENT_OUTPUT_TRUNCATED}
        errorCode="ERR_AGENT_OUTPUT_TRUNCATED"
        isAiQuotaLimit={false}
        isNetworkQuotaLimit={false}
        aiSendBlocked={true}
        canRetry={false}
        isMobile={false}
        onRetry={vi.fn()}
        onQuickDraftAction={onQuickDraft}
        onOpenUpgradeModal={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "继续完成" })).toBeNull();
  });

  it("uses zero-write copy on wall_clock IterationExhaustedCard when savedFiles is false", () => {
    const { rerender } = render(
      <IterationExhaustedCard
        card={{ type: "iteration_exhausted", layer: "tool_call", limit: "wall_clock", savedFiles: false }}
        nextStepsBlocked={false}
      />,
    );
    expect(screen.getByText(zhChat.workflow.timeLimitSummaryNoWrites)).toBeInTheDocument();
    expect(screen.queryByText(/已写好的内容均已保存/)).toBeNull();

    // Preserves saved copy when savedFiles is true or omitted (legacy rows)
    rerender(
      <IterationExhaustedCard
        card={{ type: "iteration_exhausted", layer: "tool_call", limit: "wall_clock", savedFiles: true }}
        nextStepsBlocked={false}
      />,
    );
    expect(screen.getByText(zhChat.workflow.timeLimitSummary)).toBeInTheDocument();
    expect(enChat.workflow.timeLimitSummaryNoWrites).toContain("no files were written");
  });

  it.each([
    [{ savedFiles: true, closingReply: true }, "timeLimitReplied"],
    [{ savedFiles: true, closingReply: false }, "timeLimitNoReply"],
    [{ savedFiles: false, closingReply: true }, "timeLimitRepliedNoWrites"],
    [{ savedFiles: false, closingReply: false }, "timeLimitSummaryNoWrites"],
    [{ savedFiles: true }, "timeLimitSummary"],
  ] as const)("time-limit card %o says %s, with a paused variant", (facts, key) => {
    const copy = zhChat.workflow as Record<string, string>;
    const card = { type: "iteration_exhausted" as const, layer: "tool_call" as const, limit: "wall_clock", ...facts };
    const { rerender } = render(<IterationExhaustedCard card={card} nextStepsBlocked={false} />);
    expect(screen.getByText(copy[key])).toBeInTheDocument();
    rerender(<IterationExhaustedCard card={card} nextStepsBlocked />);
    expect(screen.getByText(copy[`${key}Paused`])).toBeInTheDocument();
    expect(copy[`${key}Paused`]).not.toContain("继续完成");
  });

  it("sanitizes only a bounded tail slice when collapsed on 200k-char streaming text and renders full text on expand", () => {
    const sanitizeSpy = vi.spyOn(thinkingDisplay, "sanitizeThinkingForDisplay");
    const longPrefix = `${"先整理人物关系与时间线，确保伏笔前后呼应。\n".repeat(10000)}`;
    const tailLine = "最后确认第三幕反转的关键道具归属。";
    const hugeContent = `${longPrefix}${tailLine}`;
    expect(hugeContent.length).toBeGreaterThan(200_000);

    render(<ThinkingContent content={hugeContent} isStreaming={true} />);

    // Collapsed render must only sanitize a bounded tail (<= 2000 chars), never the full 200k string.
    expect(sanitizeSpy).toHaveBeenCalledTimes(1);
    expect(sanitizeSpy.mock.calls[0][0].length).toBeLessThanOrEqual(2000);
    expect(screen.getByTestId("thinking-live-preview")).toHaveTextContent("最后确认第三幕反转的关键道具归属。");

    // Expanding switches to full content sanitization and renders full text.
    fireEvent.click(screen.getByRole("button"));
    expect(sanitizeSpy).toHaveBeenCalledTimes(2);
    expect(sanitizeSpy.mock.calls[1][0].length).toBe(hugeContent.length);
  });

  it("does not unmount collapsed ThinkingContent when the last 2000 chars contain only filtered markers", () => {
    const longReasoning = "先确定核心冲突和人物动机。\n".repeat(200);
    const noiseTail = "<file>\n</file>\n".repeat(200);
    const content = `${longReasoning}${noiseTail}`;

    render(<ThinkingContent content={content} isStreaming={true} />);
    expect(screen.getByRole("button")).toBeInTheDocument();
  });
});
