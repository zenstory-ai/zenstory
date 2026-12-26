import { beforeEach, describe, expect, it } from "vitest";
import { getAcquisition, rememberAcquisition } from "../acquisition";

const at = (pathname: string, search = "") => ({ pathname, search, hostname: "app.zenstory.ai" });
const DAY = 24 * 60 * 60 * 1000;

describe("acquisition", () => {
  beforeEach(() => localStorage.clear());

  it("keeps campaign codes, the referrer host and a landing path without identifiers", () => {
    rememberAcquisition(
      at("/project/3f2b6c1e-8a1d-4c3e-9b7a-2d5e6f708192", "?utm_source=Newsletter&utm_medium=email&email=a@b.c"),
      "https://www.google.com/search?q=private",
      1_000,
    );

    expect(getAcquisition(2_000)).toEqual({
      utm_source: "newsletter",
      utm_medium: "email",
      referrer_host: "www.google.com",
      landing_path: "/project/:id",
    });
  });

  it("keeps the first visit with a signal, but lets a signal replace a direct visit", () => {
    rememberAcquisition(at("/"), "", 1_000);
    rememberAcquisition(at("/register", "?source=org_header"), "https://zenstory.ai/", 2_000);
    rememberAcquisition(at("/"), "https://chatgpt.com/", 3_000);

    expect(getAcquisition(4_000)).toEqual({ source: "org_header", referrer_host: "zenstory.ai", landing_path: "/register" });
  });

  it("ignores our own redirect hops and expires after 30 days", () => {
    rememberAcquisition(at("/auth/callback"), "https://accounts.google.com/", 1_000);
    expect(getAcquisition(1_000)).toBeUndefined();

    rememberAcquisition(at("/"), "https://app.zenstory.ai/dashboard", 1_000);
    expect(getAcquisition(2_000)).toEqual({ landing_path: "/" });
    expect(getAcquisition(1_000 + 30 * DAY)).toBeUndefined();
  });
});

describe("official site handoff", () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear(); });
  const org = "https://zenstory.ai/zh";
  const link = "?lang=zh&source=org_header&org_ts=1000&org_ref=GitHub.com&utm_source=gh-oh-story&utm_medium=readme";

  it("preserves the external host, campaign and slot independently and expires from the original visit", () => {
    rememberAcquisition(at("/login", link), org, DAY);
    rememberAcquisition(at("/register"), "https://chatgpt.com", DAY + 1);
    expect(getAcquisition(DAY + 2)).toEqual({
      source: "org_header", referrer_host: "github.com", utm_source: "gh-oh-story",
      utm_medium: "readme", landing_path: "/login",
    });
    expect(getAcquisition(1000 + 30 * DAY)).toBeUndefined();
  });

  it("keeps an earlier app signal and does not treat a CTA alone as an external signal", () => {
    rememberAcquisition(at("/", "?source=home_hero"), "", 100);
    rememberAcquisition(at("/"), "https://www.bing.com/", 500);
    rememberAcquisition(at("/register", link), org, DAY);
    expect(getAcquisition(DAY)?.referrer_host).toBe("www.bing.com");
  });

  it("ignores stale handoffs and never accepts full URLs, IP addresses or internal hosts", () => {
    rememberAcquisition(at("/login", link), org, 31 * DAY);
    expect(getAcquisition(31 * DAY)).toEqual({ source: "org_header", referrer_host: "zenstory.ai", landing_path: "/login" });
    for (const host of ["https://github.com/path?token=abc", "192.0.2.1", "app.zenstory.ai", "a..b", "evil.test@test.com"]) {
      localStorage.clear();
      rememberAcquisition(at("/register", "?source=org_header&org_ts=1000&org_ref=" + encodeURIComponent(host)), org, DAY);
      expect(getAcquisition(DAY)?.referrer_host).toBe("zenstory.ai");
    }
  });

  it("allows tagged links without Referer but ignores unrelated senders", () => {
    rememberAcquisition(at("/register", link), "", DAY);
    expect(getAcquisition(DAY)?.referrer_host).toBe("github.com");
    localStorage.clear();
    rememberAcquisition(at("/login", link), "https://example.org/", DAY);
    expect(getAcquisition(DAY)).toEqual({ source: "org_header", landing_path: "/login", referrer_host: "example.org" });
  });
});
