import { describe, expect, it } from "vitest";
import {
  consumeOAuthPlanIntent,
  consumeOAuthReturnTarget,
  lastSignedInUser,
  normalizeOAuthReturnPath,
  normalizePlanIntent,
  ownedReturnTarget,
  rememberSignedInUser,
  resolveOAuthReturnPath,
  RETURN_OWNER_KEY,
  saveOAuthPlanIntent,
  saveOAuthReturnTarget,
} from "../authFlow";

describe("ownedReturnTarget", () => {
  const from = { pathname: "/project/pA", search: "?file=f1" };

  it("keeps an unowned target (cold deep link)", () => {
    expect(ownedReturnTarget({ from }, "user-b")).toBe(from);
  });

  it("keeps a target owned by the signed-in account", () => {
    expect(ownedReturnTarget({ from, [RETURN_OWNER_KEY]: "user-a" }, "user-a")).toBe(from);
  });

  it("drops a target owned by another account or an unknown account", () => {
    expect(ownedReturnTarget({ from, [RETURN_OWNER_KEY]: "user-a" }, "user-b")).toBeUndefined();
    expect(ownedReturnTarget({ from, [RETURN_OWNER_KEY]: "user-a" }, undefined)).toBeUndefined();
  });

  it("drops missing or malformed targets", () => {
    expect(ownedReturnTarget(null, "user-a")).toBeUndefined();
    expect(ownedReturnTarget({}, "user-a")).toBeUndefined();
    expect(ownedReturnTarget({ from: { pathname: 42 } }, "user-a")).toBeUndefined();
  });

  it("remembers the last signed-in account", () => {
    rememberSignedInUser("user-a");
    expect(lastSignedInUser()).toBe("user-a");
    rememberSignedInUser("user-b");
    expect(lastSignedInUser()).toBe("user-b");
    rememberSignedInUser(null);
    expect(lastSignedInUser()).toBeNull();
  });
});

describe("normalizePlanIntent", () => {
  it("returns normalized value for known plans", () => {
    expect(normalizePlanIntent("PRO")).toBe("pro");
    expect(normalizePlanIntent(" free ")).toBe("free");
  });

  it("returns null for unknown plan values", () => {
    expect(normalizePlanIntent("enterprise")).toBeNull();
    expect(normalizePlanIntent("studio")).toBeNull();
    expect(normalizePlanIntent("")).toBeNull();
    expect(normalizePlanIntent(null)).toBeNull();
    expect(normalizePlanIntent(undefined)).toBeNull();
  });
});

describe("OAuth plan intent", () => {
  it("normalizes and consumes the intent once", () => {
    sessionStorage.clear();
    saveOAuthPlanIntent(" PRO ");
    expect(consumeOAuthPlanIntent()).toBe("pro");
    expect(consumeOAuthPlanIntent()).toBeNull();
  });

  it("does not persist unknown intent", () => {
    sessionStorage.clear();
    saveOAuthPlanIntent("enterprise");
    expect(consumeOAuthPlanIntent()).toBeNull();
  });
});

describe("OAuth return path preservation", () => {
  it("normalizes safe relative paths with query and hash while rejecting open redirects and auth loops", () => {
    expect(normalizeOAuthReturnPath("/dashboard/billing?plan=pro&source=renewal_email")).toBe(
      "/dashboard/billing?plan=pro&source=renewal_email",
    );
    expect(normalizeOAuthReturnPath("/project/p1?file=f1#section")).toBe("/project/p1?file=f1#section");
    expect(normalizeOAuthReturnPath("https://evil.example/steal")).toBeNull();
    expect(normalizeOAuthReturnPath("//evil.example/steal")).toBeNull();
    expect(normalizeOAuthReturnPath("/\\evil.example/steal")).toBeNull();
    expect(normalizeOAuthReturnPath("javascript:alert(1)")).toBeNull();
    expect(normalizeOAuthReturnPath("/login?plan=pro")).toBeNull();
    expect(normalizeOAuthReturnPath("/auth/callback")).toBeNull();
    expect(normalizeOAuthReturnPath("/dashboard\n/evil")).toBeNull();
    expect(normalizeOAuthReturnPath("")).toBeNull();
  });

  it("saves, consumes once, clears stale targets, and enforces account ownership", () => {
    sessionStorage.clear();
    saveOAuthReturnTarget({
      from: { pathname: "/dashboard/billing", search: "?plan=pro&source=renewal_email" },
    });
    const cold = consumeOAuthReturnTarget();
    expect(cold).toEqual({ path: "/dashboard/billing?plan=pro&source=renewal_email" });
    expect(resolveOAuthReturnPath(cold, "any-user")).toBe("/dashboard/billing?plan=pro&source=renewal_email");
    expect(consumeOAuthReturnTarget()).toBeNull();

    // Owned target only resolves for the same signed-in user.
    saveOAuthReturnTarget({
      from: { pathname: "/project/p1", search: "?file=f1" },
      [RETURN_OWNER_KEY]: "user-a",
    });
    const owned = consumeOAuthReturnTarget();
    expect(resolveOAuthReturnPath(owned, "user-a")).toBe("/project/p1?file=f1");
    expect(resolveOAuthReturnPath(owned, "user-b")).toBeNull();
    expect(resolveOAuthReturnPath(owned, undefined)).toBeNull();

    // Saving without `from` clears any stale value.
    saveOAuthReturnTarget({ from: { pathname: "/dashboard/billing", search: "?plan=pro" } });
    saveOAuthReturnTarget(null);
    expect(consumeOAuthReturnTarget()).toBeNull();
  });
});
