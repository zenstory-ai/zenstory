import React, { useEffect, useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import i18next from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  CJK_CHAR_RE,
  NON_CJK_WORD_RE,
  countParagraphs,
  countWords,
  hasNonWhitespace,
} from "../lib/documentChunker";
import { getDateTimeFormat, getNumberFormat } from "../lib/intlCache";
import { languageOptions, languageOptionsFor } from "../lib/i18n";
import { CORE_LOCALE_NAMESPACES, LAZY_LOCALE_NAMESPACES } from "../lib/localeNamespaces";
import {
  clearWorkbenchSwrCache,
  readOnboardingNotRequiredCache,
  writeOnboardingNotRequiredCache,
} from "../lib/workbenchSwrCache";
import { AnimatedCollapse } from "../components/ui/AnimatedCollapse";
import { ProjectCard } from "../components/dashboard/ProjectCard";
import { useNow } from "../hooks/useNow";
import {
  ProjectStreamingContext,
  createProjectStreamingStore,
  useProjectStreaming,
} from "../contexts/ProjectStreamingContext";
import { useEditorTextareaLayout } from "../components/editor/useEditorTextareaLayout";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: { defaultValue?: string }) => opts?.defaultValue ?? key,
    i18n: { language: "zh" },
  }),
  initReactI18next: { type: "3rdParty", init: () => {} },
}));

function legacyCountWords(content: string): number {
  if (!content) return 0;
  const normalized = content.normalize("NFC");
  const cjkChars = (normalized.match(CJK_CHAR_RE) || []).length;
  const withoutCjk = normalized.replace(CJK_CHAR_RE, " ");
  const nonCjkWords = (withoutCjk.match(NON_CJK_WORD_RE) || []).length;
  return cjkChars + nonCjkWords;
}

describe("frontend performance regression & benchmark invariants", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("#1 isolates ProjectStreamingContext 25 Hz flushes from non-streaming consumers", () => {
    const store = createProjectStreamingStore();
    let nonStreamingRenders = 0;
    let streamingRenders = 0;

    const NonStreamingPane = React.memo(() => (
      <div data-testid="non-streaming-pane">Tree</div>
    ));

    const StreamingEditor = () => {
      const content = useProjectStreaming();
      return <div data-testid="streaming-editor">{content.length}</div>;
    };

    render(
      <ProjectStreamingContext.Provider value={store}>
        <React.Profiler
          id="non-streaming"
          onRender={() => {
            nonStreamingRenders += 1;
          }}
        >
          <NonStreamingPane />
        </React.Profiler>
        <React.Profiler
          id="streaming"
          onRender={() => {
            streamingRenders += 1;
          }}
        >
          <StreamingEditor />
        </React.Profiler>
      </ProjectStreamingContext.Provider>,
    );

    expect(nonStreamingRenders).toBe(1);
    expect(streamingRenders).toBe(1);

    // Simulate 50 streaming flushes (2 seconds at 25 Hz).
    for (let i = 1; i <= 50; i += 1) {
      act(() => {
        store.setContent("正文内容".repeat(i));
      });
    }

    expect(nonStreamingRenders).toBe(1);
    expect(streamingRenders).toBe(51);
    expect(screen.getByTestId("streaming-editor").textContent).toBe(String(4 * 50));
  });

  it("#2 countWords / countParagraphs / hasNonWhitespace preserve exact Unicode parity and run fast on 50k chars", () => {
    const edgeCases = [
      "",
      "   \n\t\u3000\n  ",
      "第一章 风起青萍之末\n\n夜色如墨，Hello world! 12345",
      "café naïve résumé 日本語ひらがなカタカナ 한국어 테스트 Кириллица العربية",
      "e\u0301 combining mark + 𠀀 astral han",
      "A\n\n  \nB\r\nC\n",
    ];

    for (const sample of edgeCases) {
      expect(countWords(sample)).toBe(legacyCountWords(sample));
      expect(countParagraphs(sample)).toBe(
        sample.split("\n").filter((line) => line.trim()).length,
      );
      expect(hasNonWhitespace(sample)).toBe(Boolean(sample.trim()));
    }

    const chapter50k = (
      "第一章 风起青萍之末\n    夜色如墨，长安城外的古道上一片寂静。林风握紧手中的长剑，望向远方灯火通明的皇城，包含English words和标点符号！\n"
    ).repeat(500);

    expect(countWords(chapter50k)).toBe(legacyCountWords(chapter50k));
    expect(countParagraphs(chapter50k)).toBe(1000);

    // Warm up JIT before timing so parallel CI CPU load does not skew V8 tier-up.
    for (let i = 0; i < 5; i += 1) {
      legacyCountWords(chapter50k);
      countWords(chapter50k);
    }

    const tOld0 = performance.now();
    for (let i = 0; i < 40; i += 1) legacyCountWords(chapter50k);
    const oldMs = performance.now() - tOld0;

    const tFast0 = performance.now();
    for (let i = 0; i < 40; i += 1) countWords(chapter50k);
    const fastMs = performance.now() - tFast0;

    expect(fastMs).toBeLessThan(oldMs);
  });

  it("#2 useEditorTextareaLayout avoids 0px collapse reflow during AI streaming", () => {
    const heightAssignments: string[] = [];
    let currentHeight = "200px";
    const fakeTextarea = {
      scrollHeight: 420,
      style: {
        get height() {
          return currentHeight;
        },
        set height(value: string) {
          heightAssignments.push(value);
          currentHeight = value;
        },
        minHeight: "200px",
      },
      getBoundingClientRect: () => ({ width: 600 }),
      clientWidth: 600,
    } as unknown as HTMLTextAreaElement;

    function Harness({ text, isStreaming }: { text: string; isStreaming: boolean }) {
      const textareaRef = React.useRef<HTMLTextAreaElement | null>(fakeTextarea);
      const contentAreaRef = React.useRef<HTMLDivElement>(null);
      useEditorTextareaLayout({
        textareaRef,
        contentAreaRef,
        displayContent: text,
        isStreaming,
      });
      return <div ref={contentAreaRef} />;
    }

    const { rerender } = render(<Harness text="初始" isStreaming={true} />);
    heightAssignments.length = 0;

    for (let i = 1; i <= 10; i += 1) {
      fakeTextarea.scrollHeight = 420 + i * 20;
      rerender(<Harness text={"流式正文".repeat(i * 10)} isStreaming={true} />);
    }

    expect(heightAssignments.length).toBeGreaterThan(0);
    expect(heightAssignments).not.toContain("0px");
  });

  it("#3 AnimatedCollapse lazy render function skips evaluating collapsed subtree children", () => {
    const renderSubtree = vi.fn(() => <div data-testid="heavy-subtree">500 chapters</div>);

    const { rerender } = render(
      <AnimatedCollapse open={false} fast>
        {renderSubtree}
      </AnimatedCollapse>,
    );

    expect(renderSubtree).not.toHaveBeenCalled();
    expect(screen.queryByTestId("heavy-subtree")).toBeNull();

    rerender(
      <AnimatedCollapse open={true} fast>
        {renderSubtree}
      </AnimatedCollapse>,
    );

    expect(renderSubtree).toHaveBeenCalled();
    expect(screen.getByTestId("heavy-subtree")).toBeInTheDocument();
  });

  it("#4 onboarding session cache is user-scoped and cleared with workbench SWR cache", () => {
    expect(readOnboardingNotRequiredCache("user-a")).toBe(false);
    expect(writeOnboardingNotRequiredCache("user-a")).toBe(true);
    expect(readOnboardingNotRequiredCache("user-a")).toBe(true);
    expect(readOnboardingNotRequiredCache("user-b")).toBe(false);

    clearWorkbenchSwrCache();
    expect(readOnboardingNotRequiredCache("user-a")).toBe(false);
  });

  it("#5 i18n loads only active language on zh boot and splits workbench namespaces out of core", async () => {
    const reads: string[] = [];
    const instance = i18next.createInstance().use({
      type: "backend",
      init() {},
      read(lng: string, ns: string, cb: (err: null, data: Record<string, string>) => void) {
        reads.push(`${lng}:${ns}`);
        cb(null, {});
      },
    });

    await instance.init({
      ...languageOptions,
      lng: "zh",
      ns: [...CORE_LOCALE_NAMESPACES],
      defaultNS: "common",
    });

    const loadedLanguages = [...new Set(reads.map((entry) => entry.split(":")[0]))];
    expect(loadedLanguages).toEqual(["zh"]);
    expect(reads.length).toBe(CORE_LOCALE_NAMESPACES.length);

    // Crawlers still fall back to zh when no language is detected.
    const crawlerOptions = languageOptionsFor("Googlebot/2.1");
    expect((crawlerOptions.fallbackLng as Record<string, string[]>).default).toEqual(["zh"]);

    // Heavy workbench namespaces are lazy, not eagerly bundled in core.
    expect(LAZY_LOCALE_NAMESPACES).toContain("chat");
    expect(LAZY_LOCALE_NAMESPACES).toContain("editor");
    expect(LAZY_LOCALE_NAMESPACES).toContain("settings");
    expect(LAZY_LOCALE_NAMESPACES).toContain("versions");
  });

  it("#6 ProjectCard debounces hover intent prefetch and cancels when pointer leaves early", () => {
    vi.useFakeTimers();
    const onPrefetch = vi.fn();
    const project = {
      id: "proj-42",
      name: "长篇测试",
      project_type: "novel" as const,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };

    render(
      <ProjectCard
        project={project}
        progress={undefined}
        onOpen={() => {}}
        onDelete={() => {}}
        onPrefetch={onPrefetch}
        alwaysShowDelete={false}
        data-testid="perf-project-card"
      />,
    );

    const card = screen.getByTestId("perf-project-card");
    fireEvent.pointerEnter(card);
    vi.advanceTimersByTime(50);
    fireEvent.pointerLeave(card);
    vi.advanceTimersByTime(100);
    expect(onPrefetch).not.toHaveBeenCalled();

    fireEvent.pointerEnter(card);
    vi.advanceTimersByTime(80);
    expect(onPrefetch).toHaveBeenCalledTimes(1);
    expect(onPrefetch).toHaveBeenCalledWith("proj-42");
  });

  it("#10 useNow shares 1 setInterval across 30 mounted consumers and cleans up on unmount", () => {
    vi.useFakeTimers();
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    const clearIntervalSpy = vi.spyOn(window, "clearInterval");

    function ClockChip() {
      const now = useNow(15_000);
      return <span>{now}</span>;
    }

    function ManyClocks({ count }: { count: number }) {
      const [ticks, setTicks] = useState(0);
      useEffect(() => {
        setTicks(count);
      }, [count]);
      return (
        <div data-ticks={ticks}>
          {Array.from({ length: count }, (_, idx) => (
            <ClockChip key={idx} />
          ))}
        </div>
      );
    }

    const { unmount } = render(<ManyClocks count={30} />);
    expect(setIntervalSpy).toHaveBeenCalledTimes(1);

    unmount();
    expect(clearIntervalSpy).toHaveBeenCalledTimes(1);
  });

  it("#11 intlCache reuses cached Intl formatters across repeated calls", () => {
    const nf1 = getNumberFormat("zh-CN", { maximumFractionDigits: 1 });
    const nf2 = getNumberFormat("zh-CN", { maximumFractionDigits: 1 });
    expect(nf1).toBe(nf2);

    const df1 = getDateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
    const df2 = getDateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
    expect(df1).toBe(df2);

    const tUncached0 = performance.now();
    for (let i = 0; i < 500; i += 1) {
      new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 }).format(1234.56);
    }
    const uncachedMs = performance.now() - tUncached0;

    const tCached0 = performance.now();
    for (let i = 0; i < 500; i += 1) {
      getNumberFormat("zh-CN", { maximumFractionDigits: 1 }).format(1234.56);
    }
    const cachedMs = performance.now() - tCached0;

    expect(cachedMs).toBeLessThan(uncachedMs);
  });
});
