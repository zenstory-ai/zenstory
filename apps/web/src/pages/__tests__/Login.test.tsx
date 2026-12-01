import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const {
  mockNavigate,
  mockLogin,
  mockGoogleLogin,
  mockGetAllProjects,
  mockOAuthEnabled,
  mockHandleSsoRedirect,
} = vi.hoisted(() => ({
  mockNavigate: vi.fn(),
  mockLogin: vi.fn(),
  mockGoogleLogin: vi.fn(),
  mockGetAllProjects: vi.fn(),
  mockOAuthEnabled: { google: false },
  mockHandleSsoRedirect: vi.fn(),
}));

vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual<typeof import("react-router-dom")>("react-router-dom");
  return {
    ...actual,
    useNavigate: () => {
      const navigate = actual.useNavigate();
      return (...args: Parameters<typeof navigate>) => {
        mockNavigate(...args);
        return navigate(...args);
      };
    },
  };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown> | string) => {
      if (typeof options === "string") {
        // Inline zh fallback, as shown when the key is missing from the bundle.
        return options;
      }
      if (options && Object.keys(options).length > 0) {
        return `${key}:${JSON.stringify(options)}`;
      }
      return key;
    },
  }),
}));

vi.mock("../../contexts/AuthContext", () => ({
  useAuth: () => ({
    login: async (identifier: string, password: string) => {
      await mockLogin(identifier, password);
      localStorage.setItem('access_token', 'offline-login-access');
      localStorage.setItem('refresh_token', 'offline-login-refresh');
    },
    googleLogin: mockGoogleLogin,
    user: null,
    loading: false,
  }),
}));

vi.mock("../../lib/api", () => ({
  projectApi: {
    getAll: mockGetAllProjects,
  },
}));

vi.mock("../../config/auth", async () => {
  const actual = await vi.importActual<typeof import("../../config/auth")>("../../config/auth");
  return {
    authConfig: {
      registrationEnabled: true,
      // The shipped default (no VITE_FORGOT_PASSWORD_ENABLED in the test env).
      forgotPasswordEnabled: actual.authConfig.forgotPasswordEnabled,
      oauthProviders: {
        google: { get enabled() { return mockOAuthEnabled.google; } },
      },
    },
    hasOAuthProviders: () => mockOAuthEnabled.google,
  };
});

vi.mock("../../lib/ssoRedirect", () => ({
  handleSsoRedirect: mockHandleSsoRedirect,
}));

vi.mock("../../components/PublicHeader", () => ({
  PublicHeader: () => <div data-testid="public-header" />,
}));

vi.mock("../../components/LoadingSpinner", () => ({
  LoadingSpinner: () => <div data-testid="loading-spinner" />,
}));

vi.mock("../../components/Logo", () => ({
  LogoMark: () => <div data-testid="logo-mark" />,
}));

import Login from "../Login";
import zhAuth from "../../../public/locales/zh/auth.json";
import { ApiError } from "../../lib/apiClient";
import { LOGIN_ATTEMPT_KEY } from "../../lib/authFlow";

const finalNavigations = () => mockNavigate.mock.calls.filter(([, options]) => !options?.state?.[LOGIN_ATTEMPT_KEY]);

const initialHistory = { url: window.location.href, state: window.history.state };
afterEach(() => {
  localStorage.clear();
  window.history.replaceState(initialHistory.state, '', initialHistory.url);
});

describe("Login", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockOAuthEnabled.google = false;
    mockGetAllProjects.mockResolvedValue([]);
    localStorage.clear();
    window.history.replaceState({}, "", "/login");
  });

  const renderPageAt = (entry: string, state?: unknown) => {
    window.history.replaceState({ usr: state }, '', entry);
    return render(<BrowserRouter><Login /></BrowserRouter>);
  };
  const renderPage = () => renderPageAt('/login' + window.location.search);
  it.each(["default", "deep-link", "external-app"])("ignores cancelled establishment before %s continuation", async target => {
    let reject!: (error: DOMException) => void;
    mockLogin.mockReturnValueOnce(new Promise<void>((_resolve, decline) => { reject = decline; }));
    const previousUrl = window.location.href;
    if (target === "external-app") window.history.pushState({}, "", "/login?redirect=https%3A%2F%2Fmanga.zenstory.ai%2Fcallback");
    try {
      renderPageAt("/login", target === "deep-link" ? { from: { pathname: "/project/p1", search: "?file=f1" } } : undefined);
      fireEvent.change(screen.getByTestId("email-input"), { target: { value: "offline@example.invalid" } });
      fireEvent.change(screen.getByTestId("password-input"), { target: { value: "offline-password" } });
      fireEvent.submit(screen.getByTestId("login-form"));
      expect(screen.getByTestId("login-submit")).toBeDisabled();
      await act(async () => { reject(new DOMException("Auth establishment superseded", "AbortError")); });
      expect(mockLogin).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(finalNavigations()).toEqual([]);
      expect(mockHandleSsoRedirect).not.toHaveBeenCalled();
      expect(mockGetAllProjects).not.toHaveBeenCalled();
      expect(screen.getByTestId("login-submit")).toBeEnabled();
      expect(screen.getByTestId("login-form")).toHaveAttribute("aria-busy", "false");
      expect(screen.queryByTestId("loading-spinner")).not.toBeInTheDocument();
    } finally {
      window.history.replaceState({}, "", previousUrl);
    }
  });

  it.each([
    new ApiError(401, "offline-api-error"),
    new TypeError("offline-type-error"),
    { name: "AbortError", message: "ordinary-object-abort-name" },
    new DOMException("ordinary-other-dom-error", "InvalidStateError"),
  ])("preserves ordinary error UI for %s", async failure => {
    mockLogin.mockRejectedValueOnce(failure);
    renderPage();
    fireEvent.change(screen.getByTestId("email-input"), { target: { value: "offline@example.invalid" } });
    fireEvent.change(screen.getByTestId("password-input"), { target: { value: "offline-password" } });
    fireEvent.submit(screen.getByTestId("login-form"));
    expect(await screen.findByRole("alert")).toHaveTextContent(failure.message);
    expect(screen.getByTestId("login-submit")).toBeEnabled();
    expect(finalNavigations()).toEqual([]);
  });

  it("disables submit until identifier and password are both provided", async () => {
    renderPage();

    const submitButton = screen.getByTestId("login-submit");
    expect(submitButton).toBeDisabled();

    fireEvent.change(screen.getByTestId("email-input"), {
      target: { value: "writer@example.com" },
    });
    expect(submitButton).toBeDisabled();

    fireEvent.change(screen.getByTestId("password-input"), {
      target: { value: "SecurePass123!" },
    });
    expect(submitButton).toBeEnabled();
  });

  it("does not render redundant inline helper text for login method", () => {
    renderPage();
    expect(screen.queryByText(/auth:login.helper/)).not.toBeInTheDocument();
  });

  it("shows the forgot-password link by default", () => {
    expect(import.meta.env.VITE_FORGOT_PASSWORD_ENABLED).toBeUndefined();
    renderPage();
    expect(screen.getByRole("link", { name: "auth:login.forgotPassword" })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
  });

  it("toggles password visibility on login form", () => {
    renderPage();
    const passwordInput = screen.getByTestId("password-input");
    expect(passwordInput).toHaveAttribute("type", "password");

    const showBtn = screen.getByRole("button", { name: "auth:register.showPassword" });
    fireEvent.click(showBtn);
    expect(passwordInput).toHaveAttribute("type", "text");

    const hideBtn = screen.getByRole("button", { name: "auth:register.hidePassword" });
    fireEvent.click(hideBtn);
    expect(passwordInput).toHaveAttribute("type", "password");
  });

  it("passes normalized plan intent through Google login", () => {
    mockOAuthEnabled.google = true;
    renderPageAt("/login?plan=PRO");
    fireEvent.click(screen.getByRole("button", { name: "auth:login.googleLogin" }));
    expect(mockGoogleLogin).toHaveBeenCalledWith({ planIntent: "pro" });
  });

  it("persists validated state.from across Google OAuth and clears stale targets when absent", () => {
    sessionStorage.clear();
    mockOAuthEnabled.google = true;
    const { unmount } = renderPageAt("/login", {
      from: {
        pathname: "/dashboard/billing",
        search: "?plan=pro&source=renewal_email",
      },
    });
    fireEvent.click(screen.getByRole("button", { name: "auth:login.googleLogin" }));
    expect(mockGoogleLogin).toHaveBeenCalledWith({ planIntent: null });
    expect(JSON.parse(sessionStorage.getItem("oauth_return_to") ?? "null")).toEqual({
      path: "/dashboard/billing?plan=pro&source=renewal_email",
    });
    unmount();

    // Starting Google login without state.from clears any previous stored target.
    renderPageAt("/login");
    fireEvent.click(screen.getByRole("button", { name: "auth:login.googleLogin" }));
    expect(sessionStorage.getItem("oauth_return_to")).toBeNull();
  });

  it("shows loading spinner and busy state while login request is pending", async () => {
    mockLogin.mockReturnValue(new Promise<void>(() => {}));
    const user = userEvent.setup();
    renderPage();

    fireEvent.change(screen.getByTestId("email-input"), {
      target: { value: "writer@example.com" },
    });
    fireEvent.change(screen.getByTestId("password-input"), {
      target: { value: "SecurePass123!" },
    });

    const submitButton = screen.getByTestId("login-submit");
    await user.click(submitButton);

    await waitFor(() => {
      expect(mockLogin).toHaveBeenCalledWith("writer@example.com", "SecurePass123!");
    });

    expect(submitButton).toBeDisabled();
    expect(screen.getByTestId("loading-spinner")).toBeInTheDocument();
    expect(screen.getByTestId("login-form")).toHaveAttribute("aria-busy", "true");
  });

  it("trims identifier and navigates to dashboard after successful login", async () => {
    const user = userEvent.setup();
    mockLogin.mockResolvedValue(undefined);
    renderPage();

    fireEvent.change(screen.getByTestId("email-input"), {
      target: { value: "  writer@example.com  " },
    });
    fireEvent.change(screen.getByTestId("password-input"), {
      target: { value: "SecurePass123!" },
    });

    await user.click(screen.getByTestId("login-submit"));

    await waitFor(() => {
      expect(mockLogin).toHaveBeenCalledWith("writer@example.com", "SecurePass123!");
    });
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/dashboard");
    });
  });

  it("restores protected deep-link search, hash, and router state after login", async () => {
    const user = userEvent.setup();
    mockLogin.mockResolvedValue(undefined);
    renderPageAt("/login", {
      from: { pathname: "/project/p1", search: "?file=f1", hash: "#selection", state: { source: "guard" } },
    });
    fireEvent.change(screen.getByTestId("email-input"), { target: { value: "writer@example.com" } });
    fireEvent.change(screen.getByTestId("password-input"), { target: { value: "SecurePass123!" } });

    await user.click(screen.getByTestId("login-submit"));

    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(
      "/project/p1?file=f1#selection",
      { replace: true, state: { source: "guard" } },
    ));
  });

  // 登出 A 后在同一 /login 记录登入 B：A 的回跳目标不能交给 B。
  it.each([
    ["different account", "user-b", "/project/pB"],
    ["same account", "user-a", "/project/pA"],
  ])("only restores an owned protected deep link for the %s", async (_label, signedInId, expected) => {
    const user = userEvent.setup();
    mockLogin.mockImplementation(async () => {
      localStorage.setItem("user", JSON.stringify({ id: signedInId }));
    });
    mockGetAllProjects.mockResolvedValue([{ id: "pB", updated_at: "2026-10-09T00:00:00Z" }]);
    renderPageAt("/login", { from: { pathname: "/project/pA" }, fromUserId: "user-a" });
    fireEvent.change(screen.getByTestId("email-input"), { target: { value: "writer@example.com" } });
    fireEvent.change(screen.getByTestId("password-input"), { target: { value: "SecurePass123!" } });

    await user.click(screen.getByTestId("login-submit"));

    await waitFor(() => expect(finalNavigations().length).toBeGreaterThan(0));
    expect(finalNavigations().map(([to]) => to)).toEqual([expected]);
    if (expected === "/project/pA") {
      expect(mockNavigate).toHaveBeenCalledWith("/project/pA", { replace: true, state: {} });
      expect(mockGetAllProjects).not.toHaveBeenCalled();
    }
  });
  it("asks for both credentials when the form is submitted with a whitespace-only account", () => {
    renderPage();

    fireEvent.change(screen.getByTestId("email-input"), { target: { value: "   " } });
    fireEvent.change(screen.getByTestId("password-input"), { target: { value: "SecurePass123!" } });
    expect(screen.getByTestId("login-submit")).toBeDisabled();

    // Enter-key / programmatic submit bypasses the disabled button.
    fireEvent.submit(screen.getByTestId("login-form"));

    expect(screen.getByRole("alert")).toHaveTextContent("请输入账号和密码");
    expect(screen.getByTestId("email-input")).toHaveAttribute("aria-invalid", "true");
    expect(mockLogin).not.toHaveBeenCalled();
    expect(zhAuth.errors.missingCredentials).toBe("请输入账号和密码");

    // Typing again clears the stale validation message.
    fireEvent.change(screen.getByTestId("email-input"), { target: { value: "writer@example.com" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  describe("returning to an external app after login", () => {
    beforeEach(() => {
      window.history.pushState({}, "", "/login?redirect=https%3A%2F%2Fmanga.zenstory.ai%2Fcallback");
    });

    afterEach(() => {
      window.history.pushState({}, "", "/");
    });

    it("explains that login worked but the app could not be reopened when the SSO hand-off fails", async () => {
      const user = userEvent.setup();
      mockLogin.mockResolvedValue(undefined);
      mockHandleSsoRedirect.mockResolvedValue({ success: false, error: "Invalid redirect URL" });
      renderPage();

      fireEvent.change(screen.getByTestId("email-input"), { target: { value: "writer@example.com" } });
      fireEvent.change(screen.getByTestId("password-input"), { target: { value: "SecurePass123!" } });
      await user.click(screen.getByTestId("login-submit"));

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "已登录，但没能返回原来的应用，请重新打开该应用再试"
      );
      expect(mockHandleSsoRedirect).toHaveBeenCalledWith("https://manga.zenstory.ai/callback");
      expect(screen.queryByText("Invalid redirect URL")).not.toBeInTheDocument();
      expect(finalNavigations()).toEqual([]);
      expect(mockGetAllProjects).not.toHaveBeenCalled();
      expect(screen.getByTestId("login-submit")).toBeEnabled();
      expect(zhAuth.errors.ssoRedirectFailed).toBe("已登录，但没能返回原来的应用，请重新打开该应用再试");
    });
  });
});


describe("Login awaited SSO cancellation", () => {
  it("quietly releases loading without fallback navigation after SSO is superseded", async () => {
    vi.clearAllMocks();
    mockLogin.mockResolvedValueOnce(undefined);
    let reject!: (error: DOMException) => void;
    mockHandleSsoRedirect.mockReturnValueOnce(new Promise((_resolve, decline) => { reject = decline; }));
    const previousUrl = window.location.href;
    window.history.replaceState({}, "", "/login?redirect=https%3A%2F%2Fapp.zenstory.ai%2Fcallback");
    try {
      render(<BrowserRouter><Login /></BrowserRouter>);
      fireEvent.change(screen.getByTestId("email-input"), { target: { value: "offline@example.invalid" } });
      fireEvent.change(screen.getByTestId("password-input"), { target: { value: "offline-password" } });
      fireEvent.submit(screen.getByTestId("login-form"));
      await waitFor(() => expect(mockHandleSsoRedirect).toHaveBeenCalledTimes(1));
      expect(screen.getByTestId("login-submit")).toBeDisabled();
      await act(async () => { reject(new DOMException("SSO redirect superseded", "AbortError")); });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(finalNavigations()).toEqual([]);
      expect(mockGetAllProjects).not.toHaveBeenCalled();
      expect(screen.getByTestId("login-submit")).toBeEnabled();
      expect(screen.getByTestId("login-form")).toHaveAttribute("aria-busy", "false");
    } finally { window.history.replaceState({}, "", previousUrl); }
  });
});

describe("Login unverified-email exit", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockOAuthEnabled.google = false;
    localStorage.clear();
  });

  const submitAt = async (entry: string, identifier: string) => {
    window.history.replaceState({}, '', entry);
    render(<BrowserRouter><Login /></BrowserRouter>);
    fireEvent.change(screen.getByTestId("email-input"), { target: { value: identifier } });
    fireEvent.change(screen.getByTestId("password-input"), { target: { value: "offline-password" } });
    fireEvent.submit(screen.getByTestId("login-form"));
    await screen.findByRole("alert");
  };

  it("offers to verify the address the server names for a username login, keeping plan intent", async () => {
    mockLogin.mockRejectedValueOnce(new ApiError(403, "ERR_AUTH_EMAIL_NOT_VERIFIED", { email: "pending@example.com" }));
    await submitAt("/login?plan=pro", "pending_writer");
    fireEvent.click(screen.getByRole("button", { name: "auth:login.goVerify" }));
    expect(mockNavigate).toHaveBeenLastCalledWith("/verify-email?plan=pro", { state: { email: "pending@example.com" } });
  });

  it("falls back to a typed email when the server does not name one", async () => {
    mockLogin.mockRejectedValueOnce(new ApiError(403, "ERR_AUTH_EMAIL_NOT_VERIFIED"));
    await submitAt("/login", " pending@example.com ");
    fireEvent.click(screen.getByRole("button", { name: "auth:login.goVerify" }));
    expect(mockNavigate).toHaveBeenLastCalledWith("/verify-email", { state: { email: "pending@example.com" } });
  });

  it("does not offer verification for other login failures", async () => {
    mockLogin.mockRejectedValueOnce(new ApiError(401, "ERR_AUTH_INVALID_CREDENTIALS"));
    await submitAt("/login", "pending@example.com");
    expect(screen.queryByRole("button", { name: "auth:login.goVerify" })).not.toBeInTheDocument();
  });

  it("prefills the account handed over from registration", () => {
    window.history.replaceState({ usr: { identifier: "existing@example.com" } }, '', "/login");
    render(<BrowserRouter><Login /></BrowserRouter>);
    expect(screen.getByTestId("email-input")).toHaveValue("existing@example.com");
  });
});
