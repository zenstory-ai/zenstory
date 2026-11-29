import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  isAiMessageLifetimeQuotaExhausted,
  isAiMessageQuotaExhausted,
} from "../../../hooks/useAiMessageQuota";
import { ChatQuotaCard } from "../ChatQuotaCard";
import { IdeaQuotaWallModal } from "../IdeaQuotaWallModal";
import { QuotaBadge } from "../QuotaBadge";
import { ChatStreamErrorCard } from "../../chat/ChatStatusBanners";
import { subscriptionApi } from "../../../lib/subscriptionApi";
import type { QuotaResponse } from "../../../types/subscription";

const paidPlanState = { isPaid: false, resolved: true };

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    i18n: { language: "zh-CN", resolvedLanguage: "zh-CN" },
    t: (key: string, opts?: string | Record<string, unknown>, extra?: Record<string, unknown>) => {
      const template =
        typeof opts === "string"
          ? opts
          : typeof opts?.defaultValue === "string"
            ? opts.defaultValue
            : key;
      const params = typeof opts === "object" && opts !== null ? opts : (extra ?? {});
      return template.replace(/\{\{(\w+)\}\}/g, (_m, k) =>
        params[k] !== undefined ? String(params[k]) : `{{${k}}}`,
      );
    },
  }),
}));

vi.mock("../../../contexts/MobileLayoutContext", () => ({
  useMobileLayout: () => ({ isMobile: false, activePanel: "chat" }),
}));

vi.mock("../../../hooks/useMediaQuery", () => ({
  useIsMobile: () => false,
}));

vi.mock("../../../hooks/usePaidPlanWhenOpen", () => ({
  usePaidPlanWhenOpen: () => paidPlanState,
}));

vi.mock("../../../hooks/useUpgradeExposure", () => ({
  useUpgradeExposure: () => ({ current: null }),
}));

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("Lifetime AI message quota UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    paidPlanState.isPaid = false;
    paidPlanState.resolved = true;
  });

  it("distinguishes lifetime exhaustion from daily exhaustion even when daily count reset to 0", () => {
    const lifetimeDone = { used: 0, limit: 3, reset_at: "2026-11-30T16:00:00Z", lifetime_used: 12, lifetime_limit: 12 };
    expect(isAiMessageLifetimeQuotaExhausted(lifetimeDone)).toBe(true);
    expect(isAiMessageQuotaExhausted(lifetimeDone)).toBe(true);

    const dailyOnlyDone = { used: 3, limit: 3, reset_at: "2026-11-30T16:00:00Z", lifetime_used: 6, lifetime_limit: 12 };
    expect(isAiMessageLifetimeQuotaExhausted(dailyOnlyDone)).toBe(false);
    expect(isAiMessageQuotaExhausted(dailyOnlyDone)).toBe(true);

    const proMetric = { used: 40, limit: -1, reset_at: null, lifetime_used: 12, lifetime_limit: -1 };
    expect(isAiMessageLifetimeQuotaExhausted(proMetric)).toBe(false);
    expect(isAiMessageQuotaExhausted(proMetric)).toBe(false);
  });

  it("ChatQuotaCard hides reset time when lifetime cap is reached and shows remaining trial on daily cap", () => {
    const { rerender } = render(
      <ChatQuotaCard
        open
        limit={3}
        resetAt="2026-11-30T16:00:00Z"
        lifetimeExhausted
        lifetimeUsed={12}
        lifetimeLimit={12}
      />,
    );
    const card = screen.getByTestId("chat-quota-card");
    expect(card.textContent).toContain("12");
    expect(card.textContent).not.toContain("00:00");
    expect(card.textContent).not.toContain("明天");

    rerender(
      <ChatQuotaCard
        open
        limit={3}
        resetAt="2026-11-30T16:00:00Z"
        lifetimeExhausted={false}
        lifetimeUsed={6}
        lifetimeLimit={12}
      />,
    );
    expect(card.textContent).toContain("00:00");
    expect(card.textContent).toContain("6/12");
  });

  it("IdeaQuotaWallModal omits daily reset copy when lifetime cap is exhausted", () => {
    render(
      <IdeaQuotaWallModal
        open
        onClose={vi.fn()}
        resetAt="2026-11-30T16:00:00Z"
        lifetimeExhausted
        lifetimeLimit={12}
      />,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("12");
    expect(dialog.textContent).not.toContain("00:00");
    expect(dialog.textContent).not.toContain("明天");
  });

  it("QuotaBadge switches to blocked lifetime counter when 12/12 are used even if today is 0/3", async () => {
    vi.spyOn(subscriptionApi, "getQuota").mockResolvedValue({
      ai_conversations: {
        used: 0,
        limit: 3,
        reset_at: "2026-11-30T16:00:00Z",
        lifetime_used: 12,
        lifetime_limit: 12,
      },
      projects: { used: 1, limit: 3, reset_at: null },
      material_uploads: { used: 0, limit: 0, reset_at: null },
      material_decompositions: { used: 0, limit: 0, reset_at: null },
      skill_creates: { used: 0, limit: 3, reset_at: null },
      inspiration_copies: { used: 0, limit: 10, reset_at: null },
    } as QuotaResponse);

    renderWithQuery(<QuotaBadge compact />);
    const compact = await screen.findByTestId("quota-badge-compact");
    expect(compact.textContent).toContain("12/12");
  });

  it("ChatQuotaCard never leaks reset time on lifetime exhaustion while subscription status is still loading", () => {
    paidPlanState.resolved = false;
    render(
      <ChatQuotaCard
        open
        limit={3}
        resetAt="2026-11-30T16:00:00Z"
        lifetimeExhausted
        lifetimeUsed={12}
        lifetimeLimit={12}
      />,
    );
    const card = screen.getByTestId("chat-quota-card");
    expect(card.textContent).toContain("12");
    expect(card.textContent).not.toContain("00:00");
    expect(card.textContent).not.toContain("明天");
    expect(screen.queryByTestId("chat-quota-card-upgrade")).toBeNull();
  });

  it("ChatStreamErrorCard renders lifetime copy without reset time on ERR_QUOTA_AI_LIFETIME_EXCEEDED", () => {
    render(
      <ChatStreamErrorCard
        error="免费体验已用完"
        errorCode="ERR_QUOTA_AI_LIFETIME_EXCEEDED"
        isAiQuotaLimit
        isAiLifetimeQuotaLimit
        isNetworkQuotaLimit={false}
        aiSendBlocked={false}
        canRetry={false}
        isMobile={false}
        onRetry={vi.fn()}
        onOpenUpgradeModal={vi.fn()}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("免费 AI 写作体验已全部用完");
    expect(alert.textContent).not.toContain("00:00");
  });

  it("QuotaBadge enters warning stage with upgrade button near lifetime cap (11/12, 0/3 today)", async () => {
    vi.spyOn(subscriptionApi, "getQuota").mockResolvedValue({
      ai_conversations: {
        used: 0,
        limit: 3,
        reset_at: "2026-11-30T16:00:00Z",
        lifetime_used: 11,
        lifetime_limit: 12,
      },
      projects: { used: 1, limit: 3, reset_at: null },
      material_uploads: { used: 0, limit: 0, reset_at: null },
      material_decompositions: { used: 0, limit: 0, reset_at: null },
      skill_creates: { used: 0, limit: 3, reset_at: null },
      inspiration_copies: { used: 0, limit: 10, reset_at: null },
    } as QuotaResponse);

    renderWithQuery(<QuotaBadge />);
    const btn = await screen.findByRole("button", { name: /开通 Pro/ });
    expect(btn).toBeTruthy();
  });
});
