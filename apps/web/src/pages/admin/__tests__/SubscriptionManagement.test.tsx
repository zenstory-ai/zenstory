import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";

import { MemoryRouter } from "react-router-dom";
import SubscriptionManagement from "../SubscriptionManagement";
import { toast } from "../../../lib/toast";

const useQueryMock = vi.fn();
const useMutationMock = vi.fn();
const invalidateQueriesMock = vi.fn();
const mutateMock = vi.fn();
// When on, t() returns the component's inline fallback copy, so tests can check the wording users see.
const i18nState = vi.hoisted(() => ({ useFallback: false }));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) =>
      i18nState.useFallback && typeof fallback === "string" ? fallback : key,
    i18n: { language: "zh-CN" },
  }),
}));

vi.mock("@tanstack/react-query", () => ({
  useQuery: (...args: unknown[]) => useQueryMock(...args),
  useMutation: (...args: unknown[]) => useMutationMock(...args),
  useQueryClient: () => ({
    invalidateQueries: invalidateQueriesMock,
  }),
}));

vi.mock("../../../lib/subscriptionEntitlements", () => ({
  getLocalizedPlanDisplayName: (plan: { display_name?: string; display_name_en?: string; name?: string }) =>
    plan.display_name ?? plan.display_name_en ?? plan.name ?? "",
}));

vi.mock("../../../lib/toast", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

const defaultPlan = [
  {
    id: "plan-pro",
    name: "pro",
    display_name: "Pro",
    display_name_en: "Pro",
    price_monthly_cents: 1999,
    price_yearly_cents: 19999,
    features: {},
    is_active: true,
  },
];

const subscriptionItem = {
  id: "sub-1",
  user_id: "user-1",
  username: "writer",
  email: "writer@example.com",
  plan_name: "pro",
  plan_display_name: "Pro",
  plan_display_name_en: "Pro",
  status: "active",
  current_period_start: "2026-03-01T00:00:00Z",
  current_period_end: "2026-04-01T00:00:00Z",
  created_at: "2026-03-01T00:00:00Z",
  updated_at: "2026-03-01T00:00:00Z",
  has_subscription_record: true,
};

const mockQueries = ({
  subscriptionsData,
  subscriptionsLoading = false,
  subscriptionsError = false,
  subscriptionsErrorMessage,
  plansData = defaultPlan,
}: {
  subscriptionsData?: unknown;
  subscriptionsLoading?: boolean;
  subscriptionsError?: boolean;
  subscriptionsErrorMessage?: string;
  plansData?: unknown;
}) => {
  const refetchMock = vi.fn();

  useQueryMock.mockImplementation(({ queryKey }: { queryKey?: unknown[] }) => {
    if (Array.isArray(queryKey) && queryKey[1] === "subscriptions") {
      return {
        data: subscriptionsData,
        isLoading: subscriptionsLoading,
        isFetching: false,
        isError: subscriptionsError,
        error: subscriptionsErrorMessage ? new Error(subscriptionsErrorMessage) : null,
        refetch: refetchMock,
      };
    }

    if (Array.isArray(queryKey) && queryKey[1] === "plans") {
      return {
        data: plansData,
        isLoading: false,
        isFetching: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
      };
    }

    return {
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    };
  });

  return { refetchMock };
};

describe("SubscriptionManagement", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    i18nState.useFallback = false;
    useMutationMock.mockReturnValue({
      mutate: mutateMock,
      isPending: false,
    });
  });

  it.each([true, false])("keeps subscription header close aligned with pending=%s", (pending) => {
    mockQueries({ subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 } });
    useMutationMock.mockReturnValue({ mutate: mutateMock, isPending: pending });
    const { container } = render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    fireEvent.click(screen.getByTitle("subscriptions.modify"));
    const modal = container.ownerDocument.querySelector('[role="dialog"]')!;
    const headerClose = modal.querySelector("button")!;
    expect(screen.getByRole("button", { name: "common:cancel" }).hasAttribute("disabled")).toBe(pending);
    expect(headerClose.hasAttribute("disabled")).toBe(pending);
    if (!pending) { fireEvent.click(headerClose); expect(container.ownerDocument.querySelector('[role="dialog"]')).toBeNull(); }
  });

  it("shows loading state", () => {
    mockQueries({ subscriptionsLoading: true });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    expect(screen.getByText("common:loading")).toBeInTheDocument();
  });

  it("shows error state and supports retry", () => {
    const { refetchMock } = mockQueries({
      subscriptionsError: true,
      subscriptionsErrorMessage: "load subscriptions failed",
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    expect(screen.getByText("load subscriptions failed")).toBeInTheDocument();

    fireEvent.click(screen.getByText("common:retry"));
    expect(refetchMock).toHaveBeenCalledTimes(1);
  });

  it("shows empty state", () => {
    mockQueries({
      subscriptionsData: { items: [], total: 0, page: 1, page_size: 20 },
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    expect(screen.getByText("common:noData")).toBeInTheDocument();
  });

  it("shows server summary and filters upcoming expirations on the first page", async () => {
    mockQueries({
      subscriptionsData: {
        items: [subscriptionItem],
        total: 21,
        page: 1,
        page_size: 20,
        summary: { active: 11, expiring_soon: 7, expired: 9, cancelled: 1 },
      },
    });
    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    const summary = screen.getByRole("region", { name: "subscriptions.summaryLabel" });
    for (const label of [
      "subscriptions.statusActive", "subscriptions.statusExpiringSoon",
      "subscriptions.statusPastDue", "subscriptions.statusCanceled",
    ]) {
      expect(within(summary).getByText(label)).toBeInTheDocument();
    }
    expect(within(summary).getByText("11")).toBeInTheDocument();
    expect(within(summary).getByText("7")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "common:next" }));
    const latestSubscriptionQuery = () => useQueryMock.mock.calls
      .map(([options]) => options as { queryKey: unknown[]; queryFn: () => Promise<unknown> })
      .filter((options) => options.queryKey[1] === "subscriptions")
      .at(-1)!;

    expect(latestSubscriptionQuery().queryKey).toEqual(["admin", "subscriptions", 2, "", ""]);
    fireEvent.change(screen.getByRole("combobox", { name: "subscriptions.status" }), {
      target: { value: "expiring_soon" },
    });
    expect(latestSubscriptionQuery().queryKey).toEqual(["admin", "subscriptions", 1, "expiring_soon", ""]);

    const { adminApi } = await import("../../../lib/adminApi");
    const getSubscriptions = vi.spyOn(adminApi, "getSubscriptions").mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    await latestSubscriptionQuery().queryFn();
    expect(getSubscriptions).toHaveBeenCalledWith({
      page: 1, page_size: 20, status: "expiring_soon", search: undefined,
    });
    getSubscriptions.mockRestore();
  });

  it.each([
    ["payment", "subscriptions.grantPayment"],
    ["redemption", "subscriptions.grantRedemption"],
    ["admin", "subscriptions.grantAdmin"],
    ["unknown", "subscriptions.grantUnknown"],
  ])("renders the %s entitlement source on desktop, mobile, and details", (grantSource, label) => {
    mockQueries({
      subscriptionsData: {
        items: [{ ...subscriptionItem, grant_source: grantSource }],
        total: 1,
        page: 1,
        page_size: 20,
        summary: { active: 1, expiring_soon: 0, expired: 0, cancelled: 0 },
      },
    });
    render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    const desktopRow = screen.getByRole("row", { name: /writer@example.com/ });
    expect(within(desktopRow).getByRole("cell", { name: label })).toBeInTheDocument();
    expect(screen.getAllByText(label)).toHaveLength(2);
    fireEvent.click(within(desktopRow).getByTitle("subscriptions.viewDetails"));
    expect(within(screen.getByRole("dialog")).getByText(label)).toBeInTheDocument();
  });

  it("lets operators return from a page emptied by a subscription change", () => {
    mockQueries({ subscriptionsData: { items: [subscriptionItem], total: 21, page: 1, page_size: 20 } });
    const { rerender } = render(<SubscriptionManagement />, { wrapper: MemoryRouter });
    fireEvent.click(screen.getByRole("button", { name: "common:next" }));

    mockQueries({ subscriptionsData: { items: [], total: 20, page: 2, page_size: 20 } });
    rerender(<SubscriptionManagement />);
    fireEvent.click(screen.getByRole("button", { name: "common:previous" }));
    expect(useQueryMock.mock.calls.at(-2)?.[0]).toEqual(expect.objectContaining({
      queryKey: ["admin", "subscriptions", 1, "", ""],
    }));
  });

  it("submits duration update from modify modal", () => {
    mockQueries({
      subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 },
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    fireEvent.click(screen.getByTitle("subscriptions.modify"));
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "subscriptions.saveChanges" }));

    expect(mutateMock).toHaveBeenCalledWith({
      userId: "user-1",
      data: { plan_name: "pro", duration_days: 30 },
    });
  });

  it("shows no-changes error when submitting unchanged form", () => {
    mockQueries({
      subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 },
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    fireEvent.click(screen.getByTitle("subscriptions.modify"));
    fireEvent.click(screen.getByRole("button", { name: "subscriptions.saveChanges" }));

    expect(mutateMock).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("subscriptions.noChanges");
  });

  it("labels a user without a subscription record as the default free plan with no expiry", () => {
    i18nState.useFallback = true;
    const freeUser = {
      ...subscriptionItem,
      id: "virtual-user-2",
      user_id: "user-2",
      username: "newcomer",
      email: "newcomer@example.com",
      plan_name: "free",
      plan_display_name: "Free",
      plan_display_name_en: "Free",
      current_period_start: null,
      current_period_end: null,
      has_subscription_record: false,
    };
    mockQueries({
      subscriptionsData: { items: [subscriptionItem, freeUser], total: 2, page: 1, page_size: 20 },
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    const freeRow = screen
      .getAllByText("newcomer@example.com")
      .map((node) => node.closest("tr"))
      .find((row): row is HTMLTableRowElement => row !== null);
    expect(freeRow).toBeDefined();
    const freeCells = within(freeRow as HTMLTableRowElement);
    expect(freeCells.getByText("免费版（默认）")).toBeInTheDocument();
    expect(freeCells.getByText("长期（免费版）")).toBeInTheDocument();
    expect(freeCells.getByText("无订阅记录")).toBeInTheDocument();

    // A user with a real record keeps the normal status and date, not the free-plan wording.
    const paidRow = screen
      .getAllByText("writer@example.com")
      .map((node) => node.closest("tr"))
      .find((row): row is HTMLTableRowElement => row !== null);
    const paidCells = within(paidRow as HTMLTableRowElement);
    expect(paidCells.getByText("subscriptions.statusActive")).toBeInTheDocument();
    expect(paidCells.queryByText("免费版（默认）")).not.toBeInTheDocument();
    expect(paidCells.queryByText("长期（免费版）")).not.toBeInTheDocument();

    // The details dialog repeats the same status and expiry for the free user.
    fireEvent.click(within(freeRow as HTMLTableRowElement).getByTitle("subscriptions.viewDetails"));
    expect(screen.getByText("subscriptions.detailsTitle")).toBeInTheDocument();
    // Mobile card + table row + details dialog.
    expect(screen.getAllByText("免费版（默认）")).toHaveLength(3);
    expect(screen.getAllByText("长期（免费版）")).toHaveLength(3);
  });

  it("refuses a plan change without days and only submits once days are entered", () => {
    i18nState.useFallback = true;
    mockQueries({
      subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 },
      plansData: [
        ...defaultPlan,
        {
          id: "plan-max",
          name: "max",
          display_name: "Max",
          display_name_en: "Max",
          price_monthly_cents: 4999,
          price_yearly_cents: 49999,
          features: {},
          is_active: true,
        },
      ],
    });

    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    fireEvent.click(screen.getByTitle("subscriptions.modify"));
    fireEvent.change(screen.getByDisplayValue("Pro"), { target: { value: "max" } });
    expect(screen.getByRole("spinbutton")).toHaveValue(0);
    fireEvent.click(screen.getByRole("button", { name: "subscriptions.saveChanges" }));

    expect(toast.error).toHaveBeenCalledWith("更换套餐时请填写大于 0 的天数");
    expect(mutateMock).not.toHaveBeenCalled();
    // The dialog stays open so the admin can fill in the days.
    expect(screen.getByRole("button", { name: "subscriptions.saveChanges" })).toBeInTheDocument();

    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "subscriptions.saveChanges" }));

    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(mutateMock).toHaveBeenCalledWith({
      userId: "user-1",
      data: { plan_name: "max", duration_days: 30 },
    });
  });

  it("searches by username or email and links the user", async () => {
    mockQueries({ subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 } });
    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    fireEvent.change(screen.getByLabelText("subscriptions.searchPlaceholder"), { target: { value: " writer@ " } });
    fireEvent.keyDown(screen.getByLabelText("subscriptions.searchPlaceholder"), { key: "Enter" });

    const subscriptionCalls = useQueryMock.mock.calls
      .map(([options]) => options as { queryKey: unknown[]; queryFn: () => Promise<unknown> })
      .filter((options) => options.queryKey[1] === "subscriptions");
    const latest = subscriptionCalls[subscriptionCalls.length - 1];
    expect(latest.queryKey).toEqual(["admin", "subscriptions", 1, "", "writer@"]);

    const { adminApi } = await import("../../../lib/adminApi");
    const getSubscriptions = vi.spyOn(adminApi, "getSubscriptions").mockResolvedValue({ items: [], total: 0, page: 1, page_size: 20 });
    await latest.queryFn();
    expect(getSubscriptions).toHaveBeenCalledWith({ page: 1, page_size: 20, status: undefined, search: "writer@" });

    screen.getAllByRole("link", { name: "writer@example.com" }).forEach((link) =>
      expect(link).toHaveAttribute("href", "/admin/users/user-1"),
    );
  });

  it("exposes an accessible label on the status filter select", () => {
    mockQueries({ subscriptionsData: { items: [subscriptionItem], total: 1, page: 1, page_size: 20 } });
    render(<SubscriptionManagement />, { wrapper: MemoryRouter });

    expect(screen.getByRole("combobox", { name: "subscriptions.status" })).toBeInTheDocument();
  });
});
