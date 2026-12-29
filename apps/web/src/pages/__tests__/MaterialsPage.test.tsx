// Use a non-Beijing host timezone to prove quota reset dates still render on
// the Beijing calendar day promised by the product.
process.env.TZ = "UTC";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import MaterialsPage from "../MaterialsPage";
import { ApiError } from "../../lib/apiClient";
import { MATERIALS_UPLOAD_MAX_CHARACTERS } from "../../lib/materialUploadValidation";

const mockNavigate = vi.fn();
const mockList = vi.fn();
const mockUpload = vi.fn();
const mockDelete = vi.fn();
const mockRetry = vi.fn();
const mockGetStatus = vi.fn();
const mockGetQuota = vi.fn();
const mockGetCatalog = vi.fn();
const trackEventMock = vi.fn();
const mockToastError = vi.fn();
const mockToastSuccess = vi.fn();

vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual<typeof import("react-router-dom")>("react-router-dom");
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (
      key: string,
      defaultValueOrOptions?: string | Record<string, unknown>,
      maybeOptions?: Record<string, unknown>
    ) => {
      if (typeof defaultValueOrOptions === "string") {
        if (!maybeOptions) return defaultValueOrOptions;
        let output = defaultValueOrOptions;
        for (const [optionKey, optionValue] of Object.entries(maybeOptions)) {
          output = output.replace(`{{${optionKey}}}`, String(optionValue));
        }
        return output;
      }
      if (
        defaultValueOrOptions &&
        typeof defaultValueOrOptions === "object" &&
        "defaultValue" in defaultValueOrOptions
      ) {
        const defaultValue = defaultValueOrOptions.defaultValue;
        if (typeof defaultValue === "string") {
          let output = defaultValue;
          for (const [optionKey, optionValue] of Object.entries(defaultValueOrOptions)) {
            if (optionKey === "defaultValue") continue;
            output = output.replace(`{{${optionKey}}}`, String(optionValue));
          }
          return output;
        }
      }
      return key;
    },
    i18n: { language: "zh-CN" },
  }),
}));

const media = vi.hoisted(() => ({ isMobile: false }));
const mockGetPaymentOptions = vi.fn();

vi.mock("../../hooks/useMediaQuery", () => ({
  useIsMobile: () => media.isMobile,
  useIsTablet: () => false,
}));

vi.mock("../../lib/paymentApi", () => ({
  paymentApi: { getOptions: () => mockGetPaymentOptions() },
  paymentQueryKeys: { options: () => ["payment-options"] },
}));

vi.mock("../../components/subscription/RedeemCodeModal", () => ({
  RedeemCodeModal: ({ isOpen, source }: { isOpen: boolean; source?: string }) =>
    isOpen ? <div data-testid="redeem-modal">{source}</div> : null,
}));

vi.mock("../../lib/materialsApi", () => ({
  materialsApi: {
    list: () => mockList(),
    upload: (...args: unknown[]) => mockUpload(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
    retry: (...args: unknown[]) => mockRetry(...args),
  },
}));

vi.mock("../../lib/subscriptionApi", () => ({
  subscriptionApi: {
    getStatus: () => mockGetStatus(),
    getQuota: () => mockGetQuota(),
    getCatalog: () => mockGetCatalog(),
  },
  subscriptionQueryKeys: {
    status: () => ["subscription-status", "test-user"],
    quota: () => ["subscription-quota", "test-user"],
  },
}));

vi.mock("../../lib/analytics", () => ({
  trackEvent: (...args: unknown[]) => trackEventMock(...args),
}));

vi.mock("../../lib/frictionReport", () => ({ reportFriction: vi.fn(), reportUploadFailure: vi.fn() }));
vi.mock("../../lib/toast", () => ({
  toast: {
    error: (...args: unknown[]) => mockToastError(...args),
    success: (...args: unknown[]) => mockToastSuccess(...args),
    info: vi.fn(),
  },
}));

vi.mock("../../config/materials", () => ({
  materialsConfig: {
    relationshipsEnabled: false,
  },
}));

vi.mock("../../components/subscription/UpgradePromptModal", () => ({
  UpgradePromptModal: ({ open, title }: { open: boolean; title: string }) =>
    open ? <div data-testid="upgrade-modal">{title}</div> : null,
}));

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    );
  };
}

describe("MaterialsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    media.isMobile = false;
    mockGetPaymentOptions.mockResolvedValue({ enabled: true, payment_methods: [] });
    mockList.mockResolvedValue([]);
    mockGetCatalog.mockResolvedValue({ tiers: [] });
    mockUpload.mockResolvedValue({
      novel_id: 1,
      title: "test",
      job_id: "job-1",
      status: "pending",
      message: "ok",
    });
    mockDelete.mockResolvedValue(undefined);
    mockRetry.mockResolvedValue({ message: "retry queued" });
    mockGetStatus.mockResolvedValue({
      tier: "pro",
      status: "active",
      display_name: "Pro",
      days_remaining: 30,
      current_period_end: null,
      features: {
        materials_library_access: true,
      },
    });
    mockGetQuota.mockResolvedValue({
      ai_conversations: { used: 0, limit: -1, reset_at: null },
      projects: { used: 0, limit: -1, reset_at: null },
      material_uploads: { used: 0, limit: 5, reset_at: null },
      material_decompositions: { used: 0, limit: 5, reset_at: null },
      skill_creates: { used: 0, limit: 20, reset_at: null },
      inspiration_copies: { used: 0, limit: 10, reset_at: null },
    });
  });

  it("renders teaser state for free users and skips workspace queries", async () => {
    mockGetStatus.mockResolvedValueOnce({
      tier: "free",
      status: "none",
      display_name: "免费版",
      days_remaining: null,
      current_period_end: null,
      features: {
        materials_library_access: false,
      },
    });

    render(<MaterialsPage />, { wrapper: createWrapper() });

    await waitFor(() => {
      expect(
        screen.getByText("上传参考小说，一键拆出章节梗概、角色和世界观")
      ).toBeInTheDocument();
    });

    expect(mockList).not.toHaveBeenCalled();
    expect(trackEventMock).toHaveBeenCalledWith(
      "materials_teaser_exposed",
      expect.objectContaining({ source: "materials_teaser" }),
    );

    // Default decomposition does not produce plotlines; the paywall must not sell them.
    expect(document.body.textContent).not.toContain("剧情线");

    expect(screen.getByRole("button", { name: "查看套餐对比" })).toBeInTheDocument();
  });

  const freeStatus = {
    tier: "free",
    status: "none",
    display_name: "免费版",
    days_remaining: null,
    current_period_end: null,
    features: { materials_library_access: false },
  };
  const freeQuota = (trial: { available: boolean; used: boolean; max_chapters: number; max_characters?: number }) => ({
    ai_conversations: { used: 0, limit: 10, reset_at: null },
    projects: { used: 0, limit: 3, reset_at: null },
    material_uploads: { used: 0, limit: 0, reset_at: null },
    material_decompositions: { used: 0, limit: 0, reset_at: null },
    skill_creates: { used: 0, limit: 3, reset_at: null },
    inspiration_copies: { used: 0, limit: 10, reset_at: null },
    material_trial: { max_characters: 15_000, ...trial },
  });

  it("waits for the trial state instead of flashing the Pro teaser first", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    let resolveQuota: (value: unknown) => void = () => {};
    mockGetQuota.mockReturnValue(new Promise((resolve) => { resolveQuota = resolve; }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    await waitFor(() => expect(mockGetStatus).toHaveBeenCalled());
    // Let the plan answer render; the quota (with the trial state) is still in flight.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(screen.queryByText("上传参考小说，一键拆出章节梗概、角色和世界观")).not.toBeInTheDocument();
    expect(trackEventMock).not.toHaveBeenCalledWith("materials_teaser_exposed", expect.anything());

    await act(async () => {
      resolveQuota(freeQuota({ available: true, used: false, max_chapters: 20 }));
    });
    expect(await screen.findByTestId("materials-trial-start")).toBeInTheDocument();
  });

  it("offers a free author one trial breakdown and explains its limits before upload", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 20 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    fireEvent.click(await screen.findByTestId("materials-trial-start"));
    expect(await screen.findByTestId("materials-trial-upload-note")).toBeInTheDocument();
    expect(mockList).not.toHaveBeenCalled();
  });

  it("omits the header Pro button when the teaser card already renders it", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: false, max_chapters: 3 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const upgradeButtons = await screen.findAllByRole("button", { name: "开通 Pro" });
    expect(upgradeButtons).toHaveLength(1);
    expect(screen.queryByTestId("materials-header-upgrade")).not.toBeInTheDocument();
  });

  it("renders the header Pro entry as secondary when the page body already carries a primary trial CTA", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 20 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const trial = await screen.findByTestId("materials-trial-start");
    const headerUpgrade = screen.getByTestId("materials-header-upgrade");
    expect(headerUpgrade).toHaveTextContent("开通 Pro");
    expect(headerUpgrade.className).toContain("bg-[hsl(var(--bg-secondary))]");
    expect(headerUpgrade.className).not.toContain("bg-[hsl(var(--primary))]");
    expect(trial.className).toContain("bg-[hsl(var(--primary))]");
  });

  it("keeps the header Pro entry secondary when the trial-used banner carries the primary CTA", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 3 }));
    mockList.mockResolvedValue([
      { id: "n1", title: "试拆参考书", status: "completed", chapters_count: 3, created_at: "2026-10-09T00:00:00Z" },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const banner = await screen.findByTestId("materials-trial-banner");
    const bannerUpgrade = within(banner).getByRole("button", { name: "开通 Pro" });
    const headerUpgrade = screen.getByTestId("materials-header-upgrade");
    expect(bannerUpgrade.className).toContain("bg-[hsl(var(--primary))]");
    expect(headerUpgrade.className).toContain("bg-[hsl(var(--bg-secondary))]");
    expect(headerUpgrade.className).not.toContain("bg-[hsl(var(--primary))]");
  });

  it("renders skeleton cards with status semantics while materials are loading", () => {
    mockGetStatus.mockImplementationOnce(() => new Promise(() => {}));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("加载中…");
    expect(status.querySelectorAll(".skeleton-shimmer")).toHaveLength(3);
  });

  it("demotes the header upload button to secondary when the empty paid library carries the primary upload CTA", async () => {
    mockList.mockResolvedValueOnce([]);

    const { unmount } = render(<MaterialsPage />, { wrapper: createWrapper() });

    const bodyUpload = await screen.findByRole("button", { name: "materials:uploadFirst" });
    const headerUpload = screen.getByRole("button", { name: "materials:upload" });
    expect(bodyUpload.className).toContain("bg-[hsl(var(--primary))]");
    expect(headerUpload.className).toContain("bg-[hsl(var(--bg-secondary))]");
    expect(headerUpload.className).not.toContain("bg-[hsl(var(--primary))]");
    unmount();

    mockList.mockResolvedValueOnce([
      { id: "n1", title: "已有参考书", status: "completed", chapters_count: 5, created_at: "2026-10-09T00:00:00Z" },
    ]);
    render(<MaterialsPage />, { wrapper: createWrapper() });
    await screen.findByText("已有参考书");
    const populatedHeaderUpload = screen.getByRole("button", { name: "materials:upload" });
    expect(populatedHeaderUpload.className).toContain("bg-[hsl(var(--primary))]");
  });

  it("shows a free author their trial book with a note that only the first chapters were broken down", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([
      { id: "n1", title: "参考书", status: "completed", chapters_count: 20, created_at: "2026-10-09T00:00:00Z" },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByTestId("materials-trial-banner")).toBeInTheDocument();
    expect(await screen.findByText("参考书")).toBeInTheDocument();
    expect(screen.queryByTestId("materials-trial-start")).not.toBeInTheDocument();
  });

  it("tells the author on the card how much of a long book the trial covered", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([
      {
        id: "n1",
        title: "参考书",
        status: "completed",
        chapters_count: 20,
        trial_chapter_limit: 20,
        source_chapter_count: 150,
        created_at: "2026-10-09T00:00:00Z",
      },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByTestId("materials-trial-book-note")).toHaveTextContent(
      "免费试拆：全书 150 章，只拆了前 20 章",
    );
    expect(screen.getByTestId("materials-trial-banner")).not.toHaveTextContent("这本书");
  });

  it("does not invite an upload when the trial is used and the library is empty", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const emptyState = await screen.findByTestId("materials-trial-used-empty");
    expect(emptyState).toHaveTextContent("免费试拆已经用过了");
    // The shared dashboard empty state (same frame and type as every other empty library).
    expect(within(emptyState).getByRole("heading", { level: 3, name: "免费试拆已经用过了" })).toBeInTheDocument();
    expect(screen.queryByText("materials:uploadFirst")).not.toBeInTheDocument();
    const upgrade = within(emptyState).getByRole("button", { name: "开通 Pro" });
    // The shared page-action button: solid primary, 40px on desktop.
    expect(upgrade.className).toContain("bg-[hsl(var(--primary))]");
    expect(upgrade.className).toContain("min-h-[40px]");
    fireEvent.click(upgrade);
    expect(trackEventMock).toHaveBeenCalledWith("materials_upgrade_clicked", {
      source: "materials_trial_used",
      destination: "billing",
    });
  });

  it("gives the trial-used empty state a 44px Pro button on phones", async () => {
    media.isMobile = true;
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const emptyState = await screen.findByTestId("materials-trial-used-empty");
    expect(within(emptyState).getByRole("button", { name: "开通 Pro" }).className).toContain("min-h-[44px]");
  });

  it("while online checkout is off, offers the redeem code on the page and says why", async () => {
    mockGetPaymentOptions.mockResolvedValue({ enabled: false, payment_methods: [] });
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByTestId("materials-checkout-unavailable")).toHaveTextContent(
      "暂时不能在线付款。有兑换码的话，点「兑换码开通」就能开通 Pro。",
    );
    expect(screen.queryByTestId("materials-header-upgrade")).not.toBeInTheDocument();
    const emptyState = screen.getByTestId("materials-trial-used-empty");
    expect(within(emptyState).queryByRole("button", { name: "开通 Pro" })).not.toBeInTheDocument();

    fireEvent.click(within(emptyState).getByRole("button", { name: "兑换码开通" }));

    expect(screen.getByTestId("redeem-modal")).toHaveTextContent("materials_trial_used");
    expect(trackEventMock).toHaveBeenCalledWith("materials_upgrade_clicked", {
      source: "materials_trial_used",
      destination: "redeem",
    });
    expect(trackEventMock).not.toHaveBeenCalledWith(
      "materials_upgrade_clicked",
      expect.objectContaining({ destination: "billing" }),
    );
  });

  it("keeps 开通 Pro and no checkout notice when the payment options cannot be read", async () => {
    mockGetPaymentOptions.mockRejectedValue(new Error("network"));
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 20 }));
    mockList.mockResolvedValue([]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const emptyState = await screen.findByTestId("materials-trial-used-empty");
    await waitFor(() => expect(mockGetPaymentOptions).toHaveBeenCalled());
    await act(async () => {
      await Promise.resolve();
    });
    expect(within(emptyState).getByRole("button", { name: "开通 Pro" })).toBeInTheDocument();
    expect(screen.queryByTestId("materials-checkout-unavailable")).not.toBeInTheDocument();
  });

  it("does not ask the payment options of an author who already has the library", async () => {
    render(<MaterialsPage />, { wrapper: createWrapper() });

    await screen.findByText("materials:noMaterials");
    expect(mockGetPaymentOptions).not.toHaveBeenCalled();
    expect(screen.queryByTestId("materials-checkout-unavailable")).not.toBeInTheDocument();
  });

  const trialBook = (chapters: number) =>
    Array.from(
      { length: chapters },
      (_, index) => `第${index + 1}章 雾港\n${"雾港的灯一盏盏亮起来，他把旧信折好放回怀里。".repeat(10)}`,
    ).join("\n");

  it("tells the author before upload which chapters of the picked book the trial breaks down", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 20 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });
    fireEvent.click(await screen.findByTestId("materials-trial-start"));
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    const picked = new File([trialBook(25)], "雾港旧事.txt", { type: "text/plain" });
    fireEvent.change(fileInput, { target: { files: [picked] } });

    expect(await screen.findByTestId("materials-trial-selection-note")).toHaveTextContent(
      "这本书共 25 章，免费试拆只拆前 20 章，后 5 章不拆。",
    );
    fireEvent.click(screen.getByRole("button", { name: "materials:uploadModal.upload" }));
    await waitFor(() => expect(mockUpload).toHaveBeenCalled());
    // The whole book goes up: the server cuts it and remembers it had 25 chapters
    // (for the card note), and a just-upgraded author still gets the whole book.
    expect(mockUpload.mock.calls[0][0]).toBe(picked);
  });

  it("shows the limits and the one-time rule before a free author starts the trial", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 3 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByTestId("materials-trial-start")).toBeInTheDocument();
    expect(screen.getByTestId("materials-trial-limits")).toBeInTheDocument();
    expect(screen.getByTestId("materials-example-source")).toBeInTheDocument();
    expect(screen.queryByTestId("materials-free-try")).not.toBeInTheDocument();
  });

  it("does not offer the trial while it is unavailable", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: false, max_chapters: 0, max_characters: 0 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByTestId("materials-free-try")).toBeInTheDocument();
    expect(screen.queryByTestId("materials-trial-start")).not.toBeInTheDocument();
    expect(screen.queryByTestId("materials-trial-limits")).not.toBeInTheDocument();
  });

  it("refuses over-limit first chapters before upload", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 3, max_characters: 500 }));

    render(<MaterialsPage />, { wrapper: createWrapper() });
    fireEvent.click(await screen.findByTestId("materials-trial-start"));
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: { files: [new File([trialBook(5)], "long.txt", { type: "text/plain" })] },
    });

    expect(await screen.findByText(/trialTooManyCharacters/)).toBeInTheDocument();
    expect(screen.queryByText("long.txt")).not.toBeInTheDocument();
    expect(mockUpload).not.toHaveBeenCalled();
  });

  it("re-reads the trial state when a trial upload fails, and promises nothing about it", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: true, used: false, max_chapters: 3 }));
    mockUpload.mockRejectedValueOnce(new ApiError(503, "ERR_SERVICE_UNAVAILABLE"));

    render(<MaterialsPage />, { wrapper: createWrapper() });
    fireEvent.click(await screen.findByTestId("materials-trial-start"));
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: { files: [new File([trialBook(3)], "short.txt", { type: "text/plain" })] },
    });
    await screen.findByText("short.txt");
    const quotaReads = mockGetQuota.mock.calls.length;
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 3 }));
    mockList.mockResolvedValue([
      { id: "n1", title: "short", status: "failed", chapters_count: 0, created_at: "2026-10-09T00:00:00Z" },
    ]);
    fireEvent.click(screen.getByRole("button", { name: "materials:uploadModal.upload" }));

    await waitFor(() => expect(mockGetQuota.mock.calls.length).toBeGreaterThan(quotaReads));
    expect(await screen.findByTestId("materials-trial-banner")).toBeInTheDocument();
  });

  it("keeps a failed trial book visible and explains it, with no free retry", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 3 }));
    mockList.mockResolvedValue([
      { id: "n1", title: "参考书", status: "failed", chapters_count: 0, created_at: "2026-10-09T00:00:00Z" },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("参考书")).toBeInTheDocument();
    expect(screen.getByTestId("materials-trial-incomplete")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /common:retry|重试/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId("materials-trial-start")).not.toBeInTheDocument();
  });

  it("does not call a finished trial incomplete", async () => {
    mockGetStatus.mockResolvedValue(freeStatus);
    mockGetQuota.mockResolvedValue(freeQuota({ available: false, used: true, max_chapters: 3 }));
    mockList.mockResolvedValue([
      { id: "n1", title: "参考书", status: "completed", chapters_count: 3, created_at: "2026-10-09T00:00:00Z" },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("参考书")).toBeInTheDocument();
    expect(screen.queryByTestId("materials-trial-incomplete")).not.toBeInTheDocument();
  });

  it("states the Pro breakdown limit from the plan catalog instead of a constant", async () => {
    mockGetStatus.mockResolvedValueOnce({
      tier: "free",
      status: "none",
      display_name: "免费版",
      days_remaining: null,
      current_period_end: null,
      features: { materials_library_access: false },
    });
    mockGetCatalog.mockResolvedValueOnce({
      version: "test",
      comparison_mode: "pro_only",
      pricing_anchor_monthly_cents: 4900,
      tiers: [
        { name: "free", entitlements: { material_decompositions_monthly: 0 } },
        { name: "pro", entitlements: { material_decompositions_monthly: 8 } },
      ],
    });

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("开通 Pro 后，每月可拆解 8 次。")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("每月可拆解 5 次");
  });

  it("omits the breakdown number when the plan catalog is unavailable", async () => {
    mockGetStatus.mockResolvedValueOnce({
      tier: "free",
      status: "none",
      display_name: "免费版",
      days_remaining: null,
      current_period_end: null,
      features: { materials_library_access: false },
    });
    mockGetCatalog.mockRejectedValueOnce(new Error("catalog down"));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("开通 Pro 后，每月都能拆解参考小说。")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/每月可拆解 \d+ 次/);
  });

  it("does not fetch the plan catalog for users who already have the library", async () => {
    render(<MaterialsPage />, { wrapper: createWrapper() });
    await waitFor(() => expect(mockList).toHaveBeenCalled());
    expect(mockGetCatalog).not.toHaveBeenCalled();
  });

  it("allows retrying a material with partial decomposition errors", async () => {
    mockList.mockResolvedValueOnce([{
      id: "partial-novel", title: "Partial Novel", status: "completed_with_errors",
      chapters_count: 3, error_message: "One chapter failed",
    }]);
    render(<MaterialsPage />, { wrapper: createWrapper() });
    await screen.findByText("Partial Novel");
    // Raw (legacy) error text never reaches the card; it is mapped to a code.
    expect(screen.queryByText("One chapter failed")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(mockRetry).toHaveBeenCalledWith("partial-novel"));
  });

  it("keeps keyboard retry separate from opening the material", async () => {
    mockList.mockResolvedValueOnce([{
      id: "retry-novel", title: "Retry Novel", status: "failed",
      chapters_count: 0, error_message: "ERR_DECOMPOSITION_FAILED",
    }]);
    render(<MaterialsPage />, { wrapper: createWrapper() });
    const retry = await screen.findByRole("button", { name: "重试" });
    expect(retry.parentElement?.closest('[role="button"]')).toBeNull();
    fireEvent.keyDown(retry, { key: " " });
    expect(mockNavigate).not.toHaveBeenCalled();
    fireEvent.click(retry);
    await waitFor(() => expect(mockRetry).toHaveBeenCalledWith("retry-novel"));
  });

  it("shows exhausted state for paid users without upgrade modal", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "novel-1",
        title: "Broken Novel",
        original_filename: "broken.txt",
        status: "failed",
        chapters_count: 0,
        error_message: "failed once",
      },
    ]);
    mockGetQuota.mockResolvedValueOnce({
      ai_conversations: { used: 0, limit: -1, reset_at: null },
      projects: { used: 0, limit: -1, reset_at: null },
      material_uploads: { used: 0, limit: 5, reset_at: null },
      material_decompositions: {
        used: 5,
        limit: 5,
        reset_at: "2026-04-30T16:00:00Z",
      },
      skill_creates: { used: 0, limit: 20, reset_at: null },
      inspiration_copies: { used: 0, limit: 10, reset_at: null },
    });

    render(<MaterialsPage />, { wrapper: createWrapper() });

    await waitFor(() => {
      expect(
        screen.getByText("本月 5 次拆解已用完，将于 2026/05/01 恢复。已拆好的内容仍可查看和引用。")
      ).toBeInTheDocument();
    });

    expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("upgrade-modal")).not.toBeInTheDocument();
  });

  it("shows error state when subscription status fails instead of teaser", async () => {
    mockGetStatus.mockRejectedValueOnce(new Error("subscription failed"));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    await waitFor(() => {
      expect(
        screen.getByText("没能确认你的 Pro 状态，请重试。")
      ).toBeInTheDocument();
    });

    expect(
      screen.queryByText("上传参考小说，一键拆出章节梗概、角色和世界观")
    ).not.toBeInTheDocument();
    expect(trackEventMock).not.toHaveBeenCalledWith(
      "materials_teaser_exposed",
      expect.anything(),
    );
  });

  it("shows a retryable error when the materials list fails", async () => {
    mockList.mockRejectedValueOnce(new Error("materials offline")).mockResolvedValueOnce([]);
    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("素材列表加载失败，请重试。")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
  });

  it("blocks every upload modal close path while upload is pending", async () => {
    let resolveUpload!: () => void;
    mockUpload.mockReturnValueOnce(new Promise<void>((resolve) => { resolveUpload = resolve; }));
    render(<MaterialsPage />, { wrapper: createWrapper() });
    fireEvent.click(await screen.findByRole("button", { name: "materials:upload" }));
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["valid"], "pending.txt", { type: "text/plain" })] },
    });
    fireEvent.click(await screen.findByRole("button", { name: "materials:uploadModal.upload" }));
    expect(screen.getByRole("button", { name: "common:cancel" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByText("pending.txt")).toBeInTheDocument();
    resolveUpload();
  });

  it("supports keyboard navigation for opening material detail cards", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "novel-2",
        title: "Keyboard Novel",
        original_filename: "keyboard.txt",
        status: "completed",
        chapters_count: 12,
        error_message: null,
      },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const detailEntry = await screen.findByRole("button", {
      name: /Keyboard Novel/,
    });
    expect(detailEntry.tagName).toBe("BUTTON");
    expect(detailEntry.closest("article")).toBe(screen.getByTestId("material-card"));

    detailEntry.focus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard(" ");

    expect(mockNavigate).toHaveBeenNthCalledWith(1, "/materials/novel-2");
    expect(mockNavigate).toHaveBeenNthCalledWith(2, "/materials/novel-2");
  });


  it("surfaces material delete failures to the user", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "novel-delete-fail",
        title: "Delete Fails",
        original_filename: "delete-fails.txt",
        status: "completed",
        chapters_count: 3,
        error_message: null,
      },
    ]);
    mockDelete.mockRejectedValueOnce(new ApiError(500, "delete failed"));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    await screen.findByRole("button", { name: /Delete Fails/ });
    const deleteButton = screen.getByRole("button", { name: "删除素材" });

    fireEvent.click(deleteButton);
    fireEvent.click(screen.getByRole("button", { name: "common:delete" }));

    await waitFor(() => {
      expect(mockDelete).toHaveBeenCalledWith("novel-delete-fail");
      expect(mockToastError).toHaveBeenCalledWith("delete failed");
    });
  });

  it("shows an inline error before upload when the selected file exceeds 300k characters", async () => {
    render(<MaterialsPage />, { wrapper: createWrapper() });

    const openUploadButton = await screen.findByRole("button", {
      name: "materials:upload",
    });
    fireEvent.click(openUploadButton);

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();

    fireEvent.change(fileInput, {
      target: {
        files: [
          new File(
            ["字".repeat(MATERIALS_UPLOAD_MAX_CHARACTERS + 1)],
            "too-long.txt",
            { type: "text/plain" },
          ),
        ],
      },
    });

    await waitFor(() => {
      expect(
        screen.getByText("materials:uploadModal.errors.tooManyCharactersCounted")
      ).toBeInTheDocument();
    });

    expect(mockUpload).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "materials:uploadModal.upload" })
    ).toBeDisabled();
  });

  it("shows materials-specific copy when backend rejects the upload as over-limit", async () => {
    mockUpload.mockRejectedValueOnce(new ApiError(400, "ERR_FILE_CONTENT_TOO_LONG"));

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const openUploadButton = await screen.findByRole("button", {
      name: "materials:upload",
    });
    fireEvent.click(openUploadButton);

    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: {
        files: [new File(["valid content"], "valid.txt", { type: "text/plain" })],
      },
    });

    await waitFor(() => {
      expect(screen.getByText("valid.txt")).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", { name: "materials:uploadModal.upload" })
    );

    await waitFor(() => {
      expect(
        screen.getByText("materials:uploadModal.errors.tooManyCharacters")
      ).toBeInTheDocument();
    });
  });

  it("omits export action from material list cards while keeping card navigation to detail page", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "101",
        title: "凡人修仙传",
        original_filename: "fanren.txt",
        status: "completed",
        chapters_count: 12,
        created_at: "2026-11-01T00:00:00Z",
        updated_at: "2026-11-01T00:00:00Z",
      },
      {
        id: "102",
        title: "正在拆的书",
        original_filename: "running.txt",
        status: "processing",
        chapters_count: 0,
        created_at: "2026-11-01T00:00:00Z",
        updated_at: "2026-11-01T00:00:00Z",
      },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    expect(await screen.findByText("凡人修仙传")).toBeInTheDocument();
    const cards = screen.getAllByTestId("material-card");
    const completedCard = cards.find((card) => card.textContent?.includes("凡人修仙传"))!;
    const processingCard = cards.find((card) => card.textContent?.includes("正在拆的书"))!;

    expect(within(completedCard).queryByRole("button", { name: "导出拆解（TXT）" })).not.toBeInTheDocument();
    expect(within(processingCard).queryByRole("button", { name: "导出拆解（TXT）" })).not.toBeInTheDocument();

    fireEvent.click(within(completedCard).getByRole("button", { name: "查看素材详情: 凡人修仙传" }));
    expect(mockNavigate).toHaveBeenCalledWith("/materials/101");
  });

  it("renders keyboard-accessible upload trigger button and labeled title field in upload modal", async () => {
    mockList.mockResolvedValueOnce([]);
    render(<MaterialsPage />, { wrapper: createWrapper() });

    const uploadBtn = await screen.findByRole("button", { name: "materials:upload" });
    fireEvent.click(uploadBtn);

    const fileTrigger = screen.getByRole("button", { name: /materials:uploadModal\.selectFile/ });
    expect(fileTrigger.tagName).toBe("BUTTON");
    expect(screen.getByLabelText("materials:uploadModal.titleLabel")).toBeInTheDocument();
  });

  it("renders alert with retry button when materials access status cannot be confirmed", async () => {
    mockGetStatus.mockResolvedValueOnce({
      features: {},
    } as never);

    render(<MaterialsPage />, { wrapper: createWrapper() });

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  it("shows search bar progressively for 2+ materials with 0-result clear recovery and explains disabled upload submit", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "201",
        title: "凡人修仙传",
        original_filename: "fanren.txt",
        status: "completed",
        chapters_count: 12,
        created_at: "2026-11-01T00:00:00Z",
        updated_at: "2026-11-01T00:00:00Z",
      },
      {
        id: "202",
        title: "诡秘之主",
        original_filename: "lotm.txt",
        status: "completed",
        chapters_count: 8,
        created_at: "2026-11-02T00:00:00Z",
        updated_at: "2026-11-02T00:00:00Z",
      },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });
    expect(await screen.findByText("凡人修仙传")).toBeInTheDocument();

    const search = screen.getByTestId("materials-search-input");
    fireEvent.change(search, { target: { value: "诡秘" } });
    expect(screen.getByText("诡秘之主")).toBeInTheDocument();
    expect(screen.queryByText("凡人修仙传")).not.toBeInTheDocument();

    fireEvent.change(search, { target: { value: "不存在的书" } });
    expect(screen.getByText("没有找到匹配的素材，换个关键词试试")).toBeInTheDocument();

    const clearButtons = screen.getAllByRole("button", { name: "清空搜索" });
    fireEvent.click(clearButtons[clearButtons.length - 1]);
    expect(search).toHaveValue("");
    expect(screen.getByText("凡人修仙传")).toBeInTheDocument();

    // Upload modal submit explains why it is disabled before a file is picked
    fireEvent.click(screen.getByRole("button", { name: "materials:upload" }));
    const submitBtn = screen.getByRole("button", { name: "materials:uploadModal.upload" });
    expect(submitBtn).toBeDisabled();
    expect(submitBtn).toHaveAttribute("title", "请先选择一个 .txt 文件");
  });

  it("displays neutral format and genre badge when novel_type is classified", async () => {
    mockList.mockResolvedValueOnce([
      {
        id: "301",
        title: "离婚后前夫追悔莫及",
        original_filename: "short.txt",
        status: "completed",
        chapters_count: 1,
        novel_type: "web_short",
        detected_genre: "追妻火葬场",
        created_at: "2026-12-18T00:00:00Z",
        updated_at: "2026-12-18T00:00:00Z",
      },
    ]);

    render(<MaterialsPage />, { wrapper: createWrapper() });
    expect(await screen.findByText("离婚后前夫追悔莫及")).toBeInTheDocument();
    expect(screen.getByText("短篇 · 追妻火葬场")).toBeInTheDocument();
  });
});
