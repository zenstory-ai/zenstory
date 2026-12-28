import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../lib/apiClient";
import {
  referenceMaterial, referenceCharacter, referenceStory, referencePlot, referenceStoryline,
  referenceRelationship, referenceGoldenFinger, referenceWorldview,
} from "../../test/materialReaderFixtures";

const mockNavigate = vi.fn();
const mockGet = vi.fn();
const mockGetTree = vi.fn();
const mockGetChapter = vi.fn();
const mockGetCharacters = vi.fn();
const mockGetStories = vi.fn();
const mockGetPlots = vi.fn();
const mockGetStoryLines = vi.fn();
const mockGetRelationships = vi.fn();
const mockGetGoldenFingers = vi.fn();
const mockGetWorldView = vi.fn();
const mockRetry = vi.fn();
const mockExportBreakdown = vi.fn();
const mockGetStatus = vi.fn();
const materialsConfigState = vi.hoisted(() => ({ relationshipsEnabled: false }));
const mediaState = vi.hoisted(() => ({ isMobile: false }));
const routeState = vi.hoisted(() => ({ novelId: "novel-1" }));

vi.mock("react-router-dom", async () => ({
  ...(await vi.importActual<typeof import("react-router-dom")>("react-router-dom")),
  useNavigate: () => mockNavigate,
  useParams: () => ({ novelId: routeState.novelId }),
}));

vi.mock("react-i18next", () => ({
  initReactI18next: { type: "3rdParty", init: vi.fn() },
  useTranslation: () => ({
    t: (key: string, opts?: string | Record<string, unknown>) => {
      if (typeof opts === "string") return opts;
      if (opts && typeof opts === "object") {
        if (key === "materials:detail.trialCoverageExact") return `仅涵盖前${String(opts.included)}/${String(opts.source)}章；梗概和分类仅基于该范围。`;
        if (key === "materials:detail.trialCoverageMaximum") return `最多涵盖前${String(opts.limit)}章；梗概和分类仅基于实际纳入范围。`;
        if (key === "materials:detail.openCategoryCount") return `打开${String(opts.category).replace("materials:detail.", "")}目录，${String(opts.count)}项`;
        if (key === "materials:detail.openCategoryUnknown") return `打开${String(opts.category).replace("materials:detail.", "")}目录，数量未知`;
        if ("defaultValue" in opts && typeof opts.defaultValue === "string") return opts.defaultValue;
        if ("number" in opts) return `${key} ${String(opts.number)}`;
        if ("range" in opts) return `${key} ${String(opts.range)}`;
      }
      return key;
    },
  }),
}));

vi.mock("../../hooks/useMediaQuery", () => ({ useIsMobile: () => mediaState.isMobile }));
vi.mock("../../config/materials", () => ({
  materialsConfig: { get relationshipsEnabled() { return materialsConfigState.relationshipsEnabled; } },
}));
vi.mock("../../lib/materialsApi", () => ({
  materialsApi: {
    get: (...a: unknown[]) => mockGet(...a),
    getTree: (...a: unknown[]) => mockGetTree(...a),
    getChapter: (...a: unknown[]) => mockGetChapter(...a),
    getCharacters: (...a: unknown[]) => mockGetCharacters(...a),
    getStories: (...a: unknown[]) => mockGetStories(...a),
    getPlots: (...a: unknown[]) => mockGetPlots(...a),
    getStoryLines: (...a: unknown[]) => mockGetStoryLines(...a),
    getRelationships: (...a: unknown[]) => mockGetRelationships(...a),
    getGoldenFingers: (...a: unknown[]) => mockGetGoldenFingers(...a),
    getWorldView: (...a: unknown[]) => mockGetWorldView(...a),
    retry: (...a: unknown[]) => mockRetry(...a),
    exportBreakdown: (...a: unknown[]) => mockExportBreakdown(...a),
  },
}));
vi.mock("../../lib/subscriptionApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/subscriptionApi")>()),
  subscriptionApi: { getStatus: () => mockGetStatus() },
}));
vi.mock("../../lib/errorHandler", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/errorHandler")>()),
  translateError: (code: string) => `translated:${code}`,
}));
vi.mock("../../components/subscription/MaterialsUpgradePrompt", () => ({
  MaterialsUpgradeNotice: ({ source }: { source: string }) => <div data-testid="materials-upgrade-notice">{source}</div>,
}));

import MaterialDetailPage from "../MaterialDetailPage";

const baseMaterial = (overrides: Record<string, unknown> = {}) => ({
  id: "novel-1", title: "Novel One", status: "completed",
  chapters_count: 0, characters_count: 0, story_lines_count: 0, golden_fingers_count: 0, has_world_view: false,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  ...overrides,
});

function renderPage(gcTime = 0) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime } } });
  const makeUi = () => <QueryClientProvider client={queryClient}><MemoryRouter><MaterialDetailPage /></MemoryRouter></QueryClientProvider>;
  const view = render(makeUi());
  return { ...view, queryClient, rerenderPage: () => view.rerender(makeUi()) };
}

const folderRe = (name: string) => new RegExp(`^materials:detail\\.${name}`);

describe("MaterialDetailPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    materialsConfigState.relationshipsEnabled = false;
    mediaState.isMobile = false;
    routeState.novelId = "novel-1";
    mockGetStatus.mockResolvedValue({ tier: "pro", features: { materials_library_access: true } });
    mockGetTree.mockResolvedValue({ tree: [{ id: "chapter-node-1", type: "chapter", title: "Opening Chapter", metadata: { chapter_number: 1 } }] });
    mockGetChapter.mockResolvedValue({ id: "chapter-1", title: "Opening Chapter", chapter_number: 1, word_count: 1200, summary: "Chapter summary", content: "Chapter body" });
    mockGetCharacters.mockResolvedValue([{ id: "character-1", name: "Li Wei", aliases: ["Blade"], description: "A fearless lead", first_appearance_chapter_id: 101, first_appearance_chapter: 7 }]);
    mockGetStories.mockResolvedValue([{ id: "story-1", title: "Main arc", synopsis: "Story synopsis", story_type: "Adventure", core_objective: "Save the city", core_conflict: "Enemy invasion", themes: '["hope","sacrifice"]', chapter_range: "1-5" }]);
    mockGetPlots.mockResolvedValue([{ id: 1, description: "Hidden betrayal", plot_type: "Twist", characters: ["Li Wei", "Mentor"] }]);
    mockGetStoryLines.mockResolvedValue([{ id: 1, title: "Revenge path", description: "A revenge storyline", main_characters: ["Li Wei"], themes: ["justice"], stories_count: 2 }]);
    mockGetRelationships.mockResolvedValue([{ id: 1, character_a_name: "Li Wei", character_b_name: "Mentor" }]);
    mockGetGoldenFingers.mockResolvedValue([{ id: 1, name: "Phoenix Core" }]);
    mockGetWorldView.mockResolvedValue({ id: 1, power_system: "Qi", world_structure: "Three realms", key_forces: ["Court"] });
    mockGet.mockResolvedValue(baseMaterial());
  });

  describe("Overview, source facts, and trial coverage", () => {
    it("opens on a complete overview and exposes only allowlisted source facts", async () => {
      mockGet.mockResolvedValue({
        ...referenceMaterial, author: "林海",
        synopsis: "第一段梗概。\n第二行保留。\n\n```text\n完整代码块\n```",
        source_meta: {
          original_filename: "山海故人.txt", file_size: 2048, char_count: 45678, chapter_count: 10,
          source_char_count: 126000, source_chapter_count: 24, trial_chapter_limit: 10,
          file_path: "/private/uploads/secret.txt", md5: "internal-md5", private_note: "never-render-this",
        },
      });
      const { container } = renderPage();
      const overview = await screen.findByRole("article", { name: "materials:detail.overview" });
      expect(overview).toHaveTextContent("林海");
      await within(overview).findByText("完整代码块");
      expect(within(overview).getByText(/第一段梗概/).textContent).toBe("第一段梗概。\n第二行保留。");
      expect(within(overview).getByText("完整代码块").tagName).toBe("CODE");
      for (const expected of ["山海故人.txt", "45,678", "126,000", "仅涵盖前10/24章；梗概和分类仅基于该范围。"]) {
        expect(overview).toHaveTextContent(expected);
      }
      expect(overview).not.toHaveTextContent("materials:detail.wholeBook");
      for (const secret of ["/private/uploads/secret.txt", "internal-md5", "never-render-this"]) {
        expect(container).not.toHaveTextContent(secret);
      }
      expect(mockGetTree).not.toHaveBeenCalled();
    });

    it.each([
      { label: "formats GB file size without leaking path", source_meta: { original_filename: "archive.txt", file_size: 2 * 1024 * 1024 * 1024, file_path: "/private/uploads/archive.txt" }, includes: "2 GB", excludes: "/private/uploads/archive.txt" },
      { label: "omits trial truncation when fully admitted", source_meta: { char_count: 12000, chapter_count: 6, source_char_count: 12000, source_chapter_count: 6, trial_chapter_limit: 10 }, includes: null, excludes: /仅涵盖|最多涵盖/ },
      { label: "describes cap-only legacy material as maximum", source_meta: { trial_chapter_limit: 10 }, includes: "最多涵盖前10章；梗概和分类仅基于实际纳入范围。", excludes: null },
      { label: "uses cap maximum when full-source count is absent", source_meta: { chapter_count: 5, trial_chapter_limit: 10 }, includes: "最多涵盖前10章；梗概和分类仅基于实际纳入范围。", excludes: null },
    ])("$label", async ({ source_meta, includes, excludes }) => {
      mockGet.mockResolvedValue({ ...referenceMaterial, source_meta });
      const { container } = renderPage();
      const overview = await screen.findByRole("article", { name: "materials:detail.overview" });
      if (includes) expect(overview).toHaveTextContent(includes);
      if (excludes) expect(container).not.toHaveTextContent(excludes);
    });

    it.each([
      { label: "leaves untitled front matter out of a trial book's header count", rows: 4, source_meta: { chapter_count: 3, source_chapter_count: 10, trial_chapter_limit: 3 }, header: "3" },
      { label: "shows trial chapters stored so far while the rest are pending", rows: 2, source_meta: { chapter_count: 3, source_chapter_count: 10, trial_chapter_limit: 3 }, header: "2" },
      { label: "keeps every stored entry in a paid book's header count", rows: 11, source_meta: { chapter_count: 10 }, header: "11" },
      { label: "does not invent a trial header count before chapters are stored", rows: undefined, source_meta: { chapter_count: 3, trial_chapter_limit: 3 }, header: "—" },
    ])("$label", async ({ rows, source_meta, header }) => {
      mockGet.mockResolvedValue({ ...referenceMaterial, chapters_count: rows, source_meta });
      renderPage();
      expect(await screen.findByText(/materials:detail\.readableChapters/)).toHaveTextContent(
        new RegExp(`^${header} materials:detail\\.readableChapters$`),
      );
      // The folder lists every stored entry, front matter included.
      if (rows) expect(screen.getByRole("button", { name: `打开chapters目录，${rows}项` })).toBeInTheDocument();
    });

    it("displays allowlisted novel format and detected genre in overview", async () => {
      mockGet.mockResolvedValue({
        ...referenceMaterial,
        novel_type: "web_short",
        detected_genre: "都市情感/追妻",
      });
      renderPage();
      const overview = await screen.findByRole("article", { name: "materials:detail.overview" });
      expect(overview).toHaveTextContent("materials:detail.novelFormat");
      expect(overview).toHaveTextContent("materials:novelType.web_short");
      expect(overview).toHaveTextContent("materials:detail.detectedGenre");
      expect(overview).toHaveTextContent("都市情感/追妻");
    });

    it("keeps processing and null-status sparse details readable without claiming completion", async () => {
      mockGet.mockResolvedValueOnce(baseMaterial({ title: "Processing source", status: "processing", synopsis: "范围内素材梗概", source_meta: { char_count: 8000, chapter_count: 3 } }));
      const { unmount } = renderPage();
      const processing = await screen.findByRole("article", { name: "materials:detail.overview" });
      expect(processing).toHaveTextContent("materials:detail.includedCharacterCount");
      expect(processing).toHaveTextContent("materials:detail.includedChapterCount");
      expect(processing).not.toHaveTextContent(/已完成|Completed/);
      unmount();

      mockGet.mockResolvedValueOnce(baseMaterial({ title: "Sparse source", status: null, error_message: null, source_meta: {} }));
      renderPage();
      expect(await screen.findByRole("article", { name: "materials:detail.overview" })).toBeInTheDocument();
      expect(screen.queryByText("materials:status.null")).not.toBeInTheDocument();
    });
  });

  describe("Directory navigation, search, and selection", () => {
    it.each([false, true])("opens a category from overview, clears filtering, and focuses folder (mobile=%s)", async (mobile) => {
      mediaState.isMobile = mobile;
      renderPage();
      const search = await screen.findByPlaceholderText("materials:detail.searchPlaceholder");
      fireEvent.change(search, { target: { value: "no category can match this" } });
      expect(await screen.findByText("materials:detail.noSearchResults")).toBeInTheDocument();
      if (mobile) fireEvent.click(screen.getByRole("button", { name: "materials:detail.overview" }));

      expect(screen.getByRole("button", { name: "打开stories目录，数量未知" })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "打开characters目录，0项" }));
      const folder = await screen.findByRole("button", { name: /materials:detail.characters/ });
      await waitFor(() => expect(folder).toHaveFocus());
      expect(folder).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByPlaceholderText("materials:detail.searchPlaceholder")).toHaveValue("");
    });

    it("selects one entity when reference types share an id and shows aggregate counts before lazy loading", async () => {
      mockGet.mockResolvedValue({ ...referenceMaterial, chapters_count: 18, characters_count: 7, stories_count: 0 });
      mockGetCharacters.mockResolvedValue([{ ...referenceCharacter, id: "1", name: "Same id character" }]);
      mockGetStoryLines.mockResolvedValue([{ ...referenceStoryline, id: 1, title: "Same id storyline" }]);
      mockGetStories.mockResolvedValue([]);
      renderPage();

      const chapters = await screen.findByRole("button", { name: /materials:detail.chapters/ });
      expect(chapters).toHaveAttribute("aria-expanded", "false");
      expect(chapters).toHaveTextContent("18");
      expect(screen.getByRole("button", { name: /materials:detail.characters/ })).toHaveTextContent("7");
      expect(mockGetTree).not.toHaveBeenCalled();
      expect(mockGetCharacters).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.stories/ }));
      expect(await screen.findByText("materials:detail.emptyFolder")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.characters/ }));
      fireEvent.click(await screen.findByRole("button", { name: "Same id character" }));
      fireEvent.click(screen.getByRole("button", { name: /materials:detail.storylines/ }));
      fireEvent.click(await screen.findByRole("button", { name: "Same id storyline" }));
      expect(screen.getByRole("button", { name: "Same id storyline" })).toHaveAttribute("aria-current", "true");
      expect(screen.getByRole("button", { name: "Same id character" })).not.toHaveAttribute("aria-current");
      expect(screen.getAllByRole("button").filter((b) => b.getAttribute("aria-current") === "true")).toHaveLength(1);
    });

    it("searches readable per-kind fields without premature empty results, ignores private source_meta, and clears cleanly", async () => {
      let resolveChars!: (v: unknown[]) => void;
      mockGetCharacters.mockReturnValue(new Promise((r) => { resolveChars = r; }));
      mockGet.mockResolvedValue({ ...referenceMaterial, source_meta: { file_path: "/private/secret-author-path" } });
      renderPage();
      const search = await screen.findByPlaceholderText("materials:detail.searchPlaceholder");

      fireEvent.change(search, { target: { value: "守灯人" } });
      expect(screen.queryByText("materials:detail.noSearchResults")).not.toBeInTheDocument();
      resolveChars([{ ...referenceCharacter, name: "沈砚", aliases: ["守灯人"] }]);
      expect(await screen.findByRole("button", { name: /^沈砚$/ })).toBeInTheDocument();

      fireEvent.change(search, { target: { value: "secret-author-path" } });
      expect(await screen.findByText("materials:detail.noSearchResults")).toBeInTheDocument();
      expect(screen.queryByText("/private/secret-author-path")).not.toBeInTheDocument();

      const clearBtns = screen.getAllByRole("button", { name: "common:clearSearch" });
      fireEvent.click(clearBtns[clearBtns.length - 1]);
      expect(search).toHaveValue("");
      expect(screen.queryByText("materials:detail.noSearchResults")).not.toBeInTheDocument();
    });

    it("keeps mobile directory state across overview visits and supports mobile search/detail switching", async () => {
      mediaState.isMobile = true;
      mockGet.mockResolvedValue({ ...referenceMaterial, author: "林海", synopsis: "全书梗概" });
      renderPage();

      expect(await screen.findByRole("complementary", { name: "materials:detail.contents" })).toBeInTheDocument();
      const search = screen.getByPlaceholderText("materials:detail.searchPlaceholder");
      fireEvent.change(search, { target: { value: "Li Wei" } });
      expect(await screen.findByRole("button", { name: /^Li Wei$/ })).toBeInTheDocument();
      await waitFor(() => expect(screen.queryByRole("button", { name: /materials:detail.chapters/ })).not.toBeInTheDocument());

      fireEvent.click(screen.getByRole("button", { name: "materials:detail.overview" }));
      expect(await screen.findByRole("article", { name: "materials:detail.overview" })).toHaveTextContent("全书梗概");
      fireEvent.click(screen.getByRole("button", { name: "返回" }));
      expect(screen.getByPlaceholderText("materials:detail.searchPlaceholder")).toHaveValue("Li Wei");
      expect(screen.getByRole("button", { name: /materials:detail.characters/ })).toHaveAttribute("aria-expanded", "true");

      fireEvent.click(screen.getByRole("button", { name: /^Li Wei$/ }));
      expect(await screen.findByText("A fearless lead")).toBeInTheDocument();
    });

    it("keeps failed search folders retryable and resets lazy folder state when navigating to another novel", async () => {
      mockGetCharacters
        .mockRejectedValueOnce(new Error("temporary search failure"))
        .mockResolvedValueOnce([{ id: "retry-search", name: "Retry Search Hero" }])
        .mockResolvedValueOnce([{ id: "character-2", name: "New Hero" }]);
      const { rerenderPage } = renderPage(Infinity);
      expect(await screen.findByText("Novel One")).toBeInTheDocument();

      const search = screen.getByPlaceholderText("materials:detail.searchPlaceholder");
      fireEvent.change(search, { target: { value: "Retry Search" } });
      expect(await screen.findByText("加载失败。")).toBeInTheDocument();
      expect(mockGetCharacters).toHaveBeenCalledTimes(1);

      fireEvent.change(search, { target: { value: "Retry Search Hero" } });
      expect(await screen.findByText("Retry Search Hero")).toBeInTheDocument();
      expect(mockGetCharacters).toHaveBeenCalledTimes(2);

      routeState.novelId = "novel-2";
      mockGet.mockResolvedValueOnce(baseMaterial({ id: "novel-2", title: "Novel Two", created_at: "2026-01-02T00:00:00Z", updated_at: "2026-01-02T00:00:00Z" }));
      rerenderPage();
      expect(await screen.findByText("Novel Two")).toBeInTheDocument();
      expect(screen.queryByText("Retry Search Hero")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: /materials:detail.characters/ }));
      expect(await screen.findByText("New Hero")).toBeInTheDocument();
      expect(mockGetCharacters).toHaveBeenLastCalledWith("novel-2");
    });
  });

  describe("Reference reading views & legacy formats", () => {
    it.each([
      { folder: "characters", node: /^沈砚$/, title: "沈砚", fields: ["protagonist", "阿砚", "守灯人", "离乡十年的修灯匠", "查明旧信的来历"], section: "characterOverview" },
      { folder: "stories", node: /^归乡与旧信$/, title: "归乡与旧信", fields: ["沈砚循着一封旧信", "找到写信的人", "保护故人与追索真相", "真相与代价", "1–12"], section: "storySynopsis" },
      { folder: "plots", node: /^老人递来的信封/, title: "materials:detail.plotTitle", fields: ["沈砚意识到", "温掌柜"], section: "plotEvent" },
      { folder: "storylines", node: /^守灯人的约定$/, title: "守灯人的约定", fields: ["每次接近真相", "陆青禾", "守约", "4"], section: "storylineOverview" },
      { folder: "relationships", node: /^沈砚 - 温掌柜$/, title: "沈砚 - 温掌柜", fields: ["温掌柜曾教沈砚修灯", "沈砚依旧愿意信任他"], section: "relationshipDescription" },
      { folder: "goldenfingers", node: /^听灯$/, title: "听灯", fields: ["触碰旧灯时", "初醒", "辨声", "暴雨之夜", "第一次听见兄长", "12"], section: "abilityDescription" },
      { folder: "worldview", node: /^materials:detail.worldviewItem$/, title: "materials:detail.worldview", fields: ["心火感知旧物", "新旧两套秩序", "旧灯铺", "巡夜司", "温掌柜", "陆青禾", "山海关", "同一段记忆只能"], section: "powerSystem" },
    ])("gives $folder a complete named reading structure without dropping its fields", async ({ folder, node, title, fields, section }) => {
      mockGet.mockResolvedValue(referenceMaterial);
      mockGetCharacters.mockResolvedValue([referenceCharacter]);
      mockGetStories.mockResolvedValue([referenceStory]);
      mockGetPlots.mockResolvedValue([referencePlot]);
      mockGetStoryLines.mockResolvedValue([referenceStoryline]);
      mockGetRelationships.mockResolvedValue([referenceRelationship]);
      mockGetGoldenFingers.mockResolvedValue([referenceGoldenFinger]);
      mockGetWorldView.mockResolvedValue(referenceWorldview);
      renderPage();
      fireEvent.click(await screen.findByRole("button", { name: folderRe(folder) }));
      fireEvent.click(await screen.findByRole("button", { name: node }));
      const article = await screen.findByRole("article", { name: title });
      expect(within(article).getByRole("heading", { level: 2, name: title })).toBeInTheDocument();
      expect(within(article).getByRole("region", { name: `materials:detail.${section}` })).toBeInTheDocument();
      await waitFor(() => { for (const f of fields) expect(article).toHaveTextContent(f); });
      expect(mockGetChapter).not.toHaveBeenCalled();
      expect(mockRetry).not.toHaveBeenCalled();
    });

    it("renders pre-formatted short-story chapter_range labels verbatim without double wrapping", async () => {
      mockGet.mockResolvedValue({ ...referenceMaterial, novel_type: "web_short" });
      mockGetStories.mockResolvedValue([
        { ...referenceStory, id: "s-sec", title: "离婚导火索", chapter_range: "第1节 - 第3节" },
        { ...referenceStory, id: "s-full", title: "全篇核心反转", chapter_range: "全文" },
      ]);
      renderPage();
      fireEvent.click(await screen.findByRole("button", { name: folderRe("stories") }));
      fireEvent.click(await screen.findByRole("button", { name: /^离婚导火索$/ }));
      const secArticle = await screen.findByRole("article", { name: "离婚导火索" });
      expect(secArticle).toHaveTextContent("第1节 - 第3节");
      expect(secArticle).not.toHaveTextContent("materials:detail.chapterRange 第1节 - 第3节");

      fireEvent.click(await screen.findByRole("button", { name: /^全篇核心反转$/ }));
      const fullArticle = await screen.findByRole("article", { name: "全篇核心反转" });
      expect(fullArticle).toHaveTextContent("全文");
      expect(fullArticle).not.toHaveTextContent("materials:detail.chapterRange 全文");
    });

    it("keeps zero-valued reference facts, omits absent sections, and preserves free-form character role", async () => {
      mockGetCharacters.mockResolvedValue([
        { ...referenceCharacter, aliases: [], archetype: null, description: null, first_appearance_chapter: 0 },
        { ...referenceCharacter, id: "char-free", name: "Free Role", archetype: "Reluctant hero" },
      ]);
      mockGetStoryLines.mockResolvedValue([{ ...referenceStoryline, stories_count: 0, description: null, themes: [], main_characters: [] }]);
      mockGetGoldenFingers.mockResolvedValue([{ ...referenceGoldenFinger, description: null, evolution_history: [{ chapter: 0 }] }]);
      renderPage();

      fireEvent.click(await screen.findByRole("button", { name: folderRe("characters") }));
      fireEvent.click(await screen.findByRole("button", { name: /^沈砚$/ }));
      let article = await screen.findByRole("article", { name: "沈砚" });
      expect(article).toHaveTextContent("materials:detail.chapter 0");
      expect(within(article).queryByRole("region")).not.toBeInTheDocument();
      expect(article).not.toHaveTextContent("materials:detail.aliases");
      expect(article).not.toHaveTextContent("materials:detail.characterArchetype");

      fireEvent.click(screen.getByRole("button", { name: /^Free Role$/ }));
      expect(await screen.findByRole("article", { name: "Free Role" })).toHaveTextContent("Reluctant hero");

      fireEvent.click(screen.getByRole("button", { name: folderRe("storylines") }));
      fireEvent.click(await screen.findByRole("button", { name: /^守灯人的约定$/ }));
      article = await screen.findByRole("article", { name: "守灯人的约定" });
      expect(article).toHaveTextContent("materials:detail.storiesCount0");
      expect(within(article).queryByRole("region")).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: folderRe("goldenfingers") }));
      fireEvent.click(await screen.findByRole("button", { name: /^听灯$/ }));
      article = await screen.findByRole("article", { name: "听灯" });
      expect(within(article).getByRole("listitem")).toHaveTextContent("materials:detail.chapterLabel0");
      expect(article).not.toHaveTextContent("1003");
    });

    it.each(["归乡, 承诺", '["归乡","承诺"]'])("preserves legacy story themes format %s", async (themes) => {
      mockGetStories.mockResolvedValue([{ ...referenceStory, themes }]);
      renderPage();
      fireEvent.click(await screen.findByRole("button", { name: folderRe("stories") }));
      fireEvent.click(await screen.findByRole("button", { name: /^归乡与旧信$/ }));
      const themesSection = await screen.findByRole("region", { name: "materials:detail.themes" });
      expect(within(themesSection).getByText("归乡")).toBeInTheDocument();
      expect(within(themesSection).getByText("承诺")).toBeInTheDocument();
    });

    it("searches stories with legacy themes and plots/storylines with absent optional lists", async () => {
      mockGetStories.mockResolvedValue([
        { ...referenceStory, id: "s-null", title: "归乡与旧信", themes: null },
        { ...referenceStory, id: "s-str", title: "孤勇之章", themes: '"孤勇"' },
      ]);
      mockGetPlots.mockResolvedValue([{ ...referencePlot, characters: undefined }]);
      mockGetStoryLines.mockResolvedValue([{ ...referenceStoryline, main_characters: undefined, themes: undefined }]);
      renderPage();
      const search = await screen.findByPlaceholderText("materials:detail.searchPlaceholder");

      for (const [query, expected] of [
        ["归乡与旧信", /^归乡与旧信$/],
        ["孤勇", /^孤勇之章$/],
        ["老人递来的信封上", new RegExp(referencePlot.description.slice(0, 20))],
        ["每次接近真相", new RegExp(referenceStoryline.title)],
      ] as const) {
        fireEvent.change(search, { target: { value: query } });
        expect(await screen.findByRole("button", { name: expected })).toBeInTheDocument();
      }
    });

    it("loads chapters lazily, preserves newlines/Markdown/XSS escaping, and hides timeline", async () => {
      mockGetChapter.mockResolvedValueOnce({
        id: "chapter-1", title: "Opening Chapter", chapter_number: 1, summary: "Chapter summary",
        content: '第一段原文。\n“第二段对白。”\n\n第三段 **重点**。\n\n<script>alert("unsafe")</script>',
      });
      const { container } = renderPage();
      expect(await screen.findByText("Novel One")).toBeInTheDocument();
      expect(screen.queryByText("materials:detail.timeline")).not.toBeInTheDocument();

      const chapters = screen.getByRole("button", { name: /materials:detail.chapters/ });
      fireEvent.click(chapters);
      expect(await screen.findByRole("button", { name: /Opening Chapter/ })).toBeInTheDocument();
      expect(mockGetTree).toHaveBeenCalledTimes(1);
      expect(mockGetChapter).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole("button", { name: /Opening Chapter/ }));
      expect(await screen.findByText("Chapter summary")).toBeInTheDocument();
      expect(mockGetChapter).toHaveBeenCalledWith("novel-1", "chapter-node-1");
      const paragraph = await screen.findByText(/第一段原文/);
      expect(paragraph.textContent).toBe('第一段原文。\n“第二段对白。”');
      expect(paragraph.closest(".material-reader-manuscript")).not.toBeNull();
      expect(screen.getByText("重点").tagName).toBe("STRONG");
      expect(container.querySelector("script")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.characters/ }));
      fireEvent.click(await screen.findByRole("button", { name: /Li Wei/ }));
      expect(await screen.findByText("A fearless lead")).toBeInTheDocument();
      expect(screen.getByText(/materials:detail.firstAppearance/).closest("div")).toHaveTextContent("7");
    });

    it("renders detailed relationship, goldenfinger evolution, and worldview factions/rules", async () => {
      materialsConfigState.relationshipsEnabled = true;
      mockGetRelationships.mockResolvedValueOnce([{ id: 1, character_a_name: "Li Wei", character_b_name: "Mentor", relationship_type: "Ally", sentiment: "Trust", description: "Their bond evolves" }]);
      mockGetGoldenFingers.mockResolvedValueOnce([{ id: 1, name: "Phoenix Core", type: "Artifact", description: "Stores ancient power", evolution_history: [{ stage: "Dormant", description: "Sleeping", chapter: "12", timestamp: "Dawn" }] }]);
      mockGetWorldView.mockResolvedValueOnce({ id: 1, power_system: "Qi", world_structure: "Three realms", key_factions: [{ name: "Court", description: "Rules the empire", leader: "Emperor", territory: "Capital" }], special_rules: "No magic after dusk" });
      renderPage();
      await screen.findByText("Novel One");

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.relationships/ }));
      fireEvent.click(await screen.findByRole("button", { name: /Li Wei - Mentor/ }));
      expect(await screen.findByText("Trust")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.goldenfingers/ }));
      fireEvent.click(await screen.findByRole("button", { name: /Phoenix Core/ }));
      expect(await screen.findByText("Dormant")).toBeInTheDocument();
      expect(screen.getByText("Sleeping")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.worldview/ }));
      fireEvent.click(await screen.findByRole("button", { name: /materials:detail.worldviewItem/ }));
      expect(await screen.findByText("Court")).toBeInTheDocument();
      expect(screen.getByText("No magic after dusk")).toBeInTheDocument();
    });
  });

  describe("Errors, retries, feature gating, and stage visibility", () => {
    it("handles loading, 404, retryable detail/chapter/folder errors, and 402 upgrade notice", async () => {
      mockGet.mockImplementationOnce(() => new Promise(() => {}));
      let view = renderPage();
      expect(screen.getByRole("status")).toHaveTextContent("加载中…");
      view.unmount();

      mockGet.mockRejectedValueOnce(new Error("network down"));
      view = renderPage();
      expect(await screen.findByRole("alert")).toHaveTextContent("素材详情加载失败，请重试。");
      expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "返回素材库" }));
      expect(mockNavigate).toHaveBeenCalledWith("/dashboard/materials");
      view.unmount();

      mockNavigate.mockClear();
      mockGet.mockRejectedValueOnce(new ApiError(404, "not found"));
      view = renderPage();
      expect(await screen.findByText("materials:detail.notFound")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
      const backOn404 = screen.getByRole("button", { name: "返回素材库" });
      expect(backOn404.className).toContain("bg-[hsl(var(--bg-secondary))]");
      fireEvent.click(backOn404);
      expect(mockNavigate).toHaveBeenCalledWith("/dashboard/materials");
      view.unmount();

      mockGet.mockResolvedValueOnce(null);
      view = renderPage();
      expect(await screen.findByText("materials:detail.notFound")).toBeInTheDocument();
      view.unmount();

      mockGet.mockRejectedValueOnce(new ApiError(402, "ERR_FEATURE_NOT_INCLUDED"));
      view = renderPage();
      expect(await screen.findByTestId("materials-upgrade-notice")).toHaveTextContent("material_detail");
      expect(screen.queryByText("素材详情加载失败，请重试。")).not.toBeInTheDocument();
      view.unmount();

      mockGetChapter.mockRejectedValueOnce(new Error("chapter read offline"));
      view = renderPage();
      fireEvent.click(await screen.findByRole("button", { name: /materials:detail.chapters/ }));
      fireEvent.click(await screen.findByRole("button", { name: /Opening Chapter/ }));
      expect(await screen.findByRole("alert")).toHaveTextContent("素材详情加载失败，请重试。");
      fireEvent.click(screen.getByRole("button", { name: "重试" }));
      expect(await screen.findByText("Chapter body")).toBeInTheDocument();
      expect(mockGetChapter).toHaveBeenCalledTimes(2);
      expect(mockRetry).not.toHaveBeenCalled();
    });

    it("retries lazy folder failures via re-expand or accessible 44px Retry button without triggering decomposition", async () => {
      mediaState.isMobile = true;
      mockGetCharacters
        .mockRejectedValueOnce(new Error("offline"))
        .mockRejectedValueOnce(new Error("still offline"))
        .mockResolvedValueOnce([{ id: "character-retry", name: "Retry Hero", description: "Loaded after retry" }]);
      renderPage();
      const folder = await screen.findByRole("button", { name: /materials:detail.characters/ });
      fireEvent.click(folder);
      expect(await screen.findByRole("alert")).toHaveTextContent("加载失败。");
      const retry = screen.getByRole("button", { name: "重试" });
      expect(retry).toHaveClass("min-h-[44px]");
      fireEvent.click(retry);
      await waitFor(() => expect(mockGetCharacters).toHaveBeenCalledTimes(2));
      fireEvent.click(folder);
      fireEvent.click(folder);
      expect(await screen.findByText("Retry Hero")).toBeInTheDocument();
      expect(mockGetCharacters).toHaveBeenCalledTimes(3);
      expect(mockRetry).not.toHaveBeenCalled();
    });

    it.each([
      { tier: "pro", access: true, expectRetry: true },
      { tier: "free", access: false, expectRetry: false },
    ])("shows failure reason for failed decomposition and retry=$expectRetry for $tier users", async ({ tier, access, expectRetry }) => {
      mockGetStatus.mockResolvedValue({ tier, features: { materials_library_access: access } });
      mockGet.mockResolvedValue(baseMaterial({ status: "failed", error_message: "ERR_MATERIAL_LLM_UNAVAILABLE" }));
      mockRetry.mockResolvedValue({ message: "ok", job_id: 2, status: "pending" });
      renderPage();

      const banner = await screen.findByRole("alert");
      expect(banner).toHaveTextContent("拆解失败");
      expect(banner).toHaveTextContent("translated:ERR_MATERIAL_LLM_UNAVAILABLE");
      await waitFor(() => expect(mockGetStatus).toHaveBeenCalled());
      if (expectRetry) {
        fireEvent.click(await screen.findByRole("button", { name: "重试" }));
        await waitFor(() => expect(mockRetry).toHaveBeenCalledWith("novel-1"));
      } else {
        expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
      }
    });

    it.each([
      { label: "hides relationships by default", flag: false, material: baseMaterial(), visible: ["characters"], hidden: ["relationships"] },
      { label: "shows relationships when flag enabled", flag: true, material: baseMaterial(), visible: ["relationships"], hidden: [] },
      { label: "shows historical relationships even when flag off", flag: false, material: baseMaterial({ title: "Historical Novel", chapters_count: 1, relationships_count: 2, enabled_stages: { relationships: false } }), visible: ["relationships"], hidden: [] },
      { label: "hides confirmed-empty disabled stages without fetching", flag: true, material: baseMaterial({ title: "Lean Novel", chapters_count: 1, plots_count: 0, stories_count: 0, story_lines_count: 0, relationships_count: 0, enabled_stages: { chapter_summaries: true, plots: false, characters: true, meta: true, synopsis: true, stories: false, relationships: false } }), visible: ["characters"], hidden: ["plots", "stories", "storylines", "relationships"] },
      { label: "keeps disabled folder visible when count is unknown", flag: false, material: baseMaterial({ title: "Unknown History", chapters_count: 1, enabled_stages: { chapter_summaries: true, plots: false, characters: true, meta: true, synopsis: true, stories: true, relationships: false } }), visible: ["plots"], hidden: [] },
      { label: "hides confirmed-empty character & meta folders when stages off", flag: false, material: baseMaterial({ title: "Plot Only", chapters_count: 1, characters_count: 0, golden_fingers_count: 0, has_world_view: false, enabled_stages: { chapter_summaries: true, plots: true, characters: false, meta: false, synopsis: true, stories: true, relationships: false } }), visible: ["plots", "stories"], hidden: ["characters", "goldenfingers", "worldview", "relationships"] },
      { label: "maps storylines to its own stage key", flag: false, material: baseMaterial({ title: "Stories Only", chapters_count: 1, story_lines_count: 0, enabled_stages: { chapter_summaries: true, plots: true, characters: true, meta: true, synopsis: true, stories: true, storylines: false, relationships: false } }), visible: ["stories"], hidden: ["storylines"] },
      { label: "keeps disabled folders usable when retried job already produced data", flag: true, material: baseMaterial({ title: "Retried Novel", chapters_count: 1, characters_count: 0, plots_count: 3, stories_count: 2, story_lines_count: 0, relationships_count: 0, golden_fingers_count: 0, has_world_view: true, enabled_stages: { chapter_summaries: true, plots: false, characters: false, meta: false, synopsis: true, stories: false, storylines: false, relationships: false } }), visible: ["plots", "stories", "worldview"], hidden: ["characters", "storylines", "relationships", "goldenfingers"] },
      { label: "keeps legacy behavior when enabled_stages is null", flag: true, material: baseMaterial({ title: "Legacy Novel", chapters_count: 1, enabled_stages: null }), visible: ["characters", "stories", "plots", "storylines", "relationships", "goldenfingers", "worldview"], hidden: [] },
    ])("stage visibility: $label", async ({ flag, material, visible, hidden }) => {
      materialsConfigState.relationshipsEnabled = flag;
      mockGet.mockResolvedValue(material);
      renderPage();
      expect(await screen.findByText(String(material.title))).toBeInTheDocument();
      expect(screen.queryByText("materials:detail.notEnabled")).not.toBeInTheDocument();
      for (const name of visible) expect(screen.getByRole("button", { name: folderRe(name) })).toBeEnabled();
      for (const name of hidden) expect(screen.queryByRole("button", { name: folderRe(name) })).not.toBeInTheDocument();
      if (hidden.includes("plots")) {
        fireEvent.change(screen.getByPlaceholderText("materials:detail.searchPlaceholder"), { target: { value: "hidden" } });
        expect(mockGetPlots).not.toHaveBeenCalled();
        expect(mockGetStories).not.toHaveBeenCalled();
        expect(mockGetStoryLines).not.toHaveBeenCalled();
        expect(mockGetRelationships).not.toHaveBeenCalled();
      }
    });
  });

  describe("Active polling & completion refresh", () => {
    it("shows pending status and polls active material details until completion", async () => {
      mockGet.mockResolvedValueOnce(baseMaterial({ title: "Queued Novel", original_filename: "queued.txt", file_size: 123, status: "pending" }));
      const { unmount } = renderPage();
      expect(await screen.findByText("Queued Novel")).toBeInTheDocument();
      expect(screen.getByText("materials:status.pending")).toBeInTheDocument();
      unmount();

      vi.useFakeTimers();
      try {
        mockGet.mockReset()
          .mockResolvedValueOnce(baseMaterial({ title: "Queued Novel", original_filename: "queued.txt", file_size: 123, status: "pending" }))
          .mockResolvedValueOnce(baseMaterial({ title: "Ready Novel", original_filename: "queued.txt", file_size: 123, status: "completed", chapters_count: 1, updated_at: "2026-01-01T00:00:03Z" }));
        renderPage();
        await act(async () => { await vi.runOnlyPendingTimersAsync(); });
        expect(screen.getByText("Ready Novel")).toBeInTheDocument();
        expect(mockGet).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    });

    it.each([
      { folder: "characters", node: /^沈砚$/, title: "沈砚", mock: mockGetCharacters, data: referenceCharacter, field: "description" },
      { folder: "stories", node: /^归乡与旧信$/, title: "归乡与旧信", mock: mockGetStories, data: referenceStory, field: "synopsis" },
      { folder: "plots", node: /^Initial reference/, title: "materials:detail.plotTitle", mock: mockGetPlots, data: referencePlot, field: "description" },
      { folder: "storylines", node: /^守灯人的约定$/, title: "守灯人的约定", mock: mockGetStoryLines, data: referenceStoryline, field: "description" },
      { folder: "relationships", node: /^沈砚 - 温掌柜$/, title: "沈砚 - 温掌柜", mock: mockGetRelationships, data: referenceRelationship, field: "description" },
      { folder: "goldenfingers", node: /^听灯$/, title: "听灯", mock: mockGetGoldenFingers, data: referenceGoldenFinger, field: "description" },
      { folder: "worldview", node: /^materials:detail.worldviewItem$/, title: "materials:detail.worldview", mock: mockGetWorldView, data: referenceWorldview, field: "power_system" },
    ])("refreshes the selected $folder detail when decomposition finishes", async ({ folder, node, title, mock, data, field }) => {
      mediaState.isMobile = true;
      const active = { ...referenceMaterial, id: "novel-1", status: "processing" };
      mockGet.mockReset().mockResolvedValue(active);
      const initial = { ...data, [field]: "Initial reference" };
      const finished = { ...data, [field]: "Final reference" };
      mock.mockReset()
        .mockResolvedValueOnce(folder === "worldview" ? initial : [initial])
        .mockResolvedValueOnce(folder === "worldview" ? finished : [finished]);
      const { queryClient } = renderPage(Infinity);
      fireEvent.click(await screen.findByRole("button", { name: folderRe(folder) }));
      fireEvent.click(await screen.findByRole("button", { name: node }));
      expect(await screen.findByText("Initial reference")).toBeInTheDocument();

      await act(async () => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed" }); });
      const article = await screen.findByRole("article", { name: title });
      await waitFor(() => expect(article).toHaveTextContent("Final reference"));
      expect(article).not.toHaveTextContent("Initial reference");
      expect(mock).toHaveBeenCalledTimes(2);
      expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "返回" }));
      expect(screen.getByRole("button", { name: folder === "plots" ? /^Final reference$/ : node })).toHaveAttribute("aria-current", "true");
      expect(mockRetry).not.toHaveBeenCalled();
    });

    it("refreshes collapsed selected reference, selected chapter (ignoring stale read), expanded empty folder, collapsed loaded folder, and pending folder on completion", async () => {
      const active = { ...referenceMaterial, id: "novel-1", status: "processing" };
      mockGet.mockReset().mockResolvedValue(active);
      mockGetCharacters.mockReset()
        .mockResolvedValueOnce([{ ...referenceCharacter, description: "Initial reference" }])
        .mockResolvedValueOnce([{ ...referenceCharacter, description: "Final reference" }]);
      let { queryClient, unmount } = renderPage(Infinity);
      const charFolder = await screen.findByRole("button", { name: /materials:detail.characters/ });
      fireEvent.click(charFolder);
      fireEvent.click(await screen.findByRole("button", { name: /^沈砚$/ }));
      expect(await screen.findByText("Initial reference")).toBeInTheDocument();
      fireEvent.click(charFolder);
      expect(charFolder).toHaveAttribute("aria-expanded", "false");
      await act(async () => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed" }); });
      expect(await screen.findByText("Final reference")).toBeInTheDocument();
      expect(charFolder).toHaveAttribute("aria-expanded", "false");
      expect(mockGetStories).not.toHaveBeenCalled();
      unmount();

      let resolveEarlierChapter!: (v: unknown) => void;
      mockGetChapter.mockReset()
        .mockImplementationOnce(() => new Promise((r) => { resolveEarlierChapter = r; }))
        .mockResolvedValueOnce({ id: "chapter-node-1", title: "Opening Chapter", chapter_number: 1, content: "Final chapter body", summary: "Final chapter summary" });
      ({ queryClient, unmount } = renderPage(Infinity));
      fireEvent.click(await screen.findByRole("button", { name: /materials:detail.chapters/ }));
      fireEvent.click(await screen.findByRole("button", { name: /Opening Chapter/ }));
      await waitFor(() => expect(mockGetChapter).toHaveBeenCalledTimes(1));
      try {
        await act(async () => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed" }); });
        expect(await screen.findByText("Final chapter summary")).toBeInTheDocument();
        expect(screen.getByText("Final chapter body")).toBeInTheDocument();
      } finally {
        await act(async () => { resolveEarlierChapter({ id: "chapter-node-1", title: "Opening Chapter", content: "Stale chapter body", summary: null }); });
      }
      expect(screen.queryByText("Stale chapter body")).not.toBeInTheDocument();
      unmount();

      let resolveCompletedChars!: (v: unknown[]) => void;
      mockGetCharacters.mockReset()
        .mockResolvedValueOnce([])
        .mockImplementationOnce(() => new Promise((r) => { resolveCompletedChars = r; }));
      ({ queryClient, unmount } = renderPage(Infinity));
      fireEvent.click(await screen.findByRole("button", { name: /materials:detail.characters/ }));
      await waitFor(() => expect(mockGetCharacters).toHaveBeenCalledTimes(1));
      act(() => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed", characters_count: 1 }); });
      await waitFor(() => expect(mockGetCharacters).toHaveBeenCalledTimes(2));
      expect(screen.queryByText("materials:detail.emptyFolder")).not.toBeInTheDocument();
      await act(async () => resolveCompletedChars([{ id: "late-character", name: "Late Hero" }]));
      expect(await screen.findByText("Late Hero")).toBeInTheDocument();
      unmount();

      mockGetCharacters.mockReset()
        .mockResolvedValueOnce([{ id: "early", name: "Early Hero" }])
        .mockResolvedValueOnce([{ id: "early", name: "Early Hero" }, { id: "late", name: "Late Hero" }]);
      ({ queryClient, unmount } = renderPage(Infinity));
      const collapsedFolder = () => screen.getByRole("button", { name: /materials:detail.characters/ });
      fireEvent.click(await screen.findByRole("button", { name: /materials:detail.characters/ }));
      expect(await screen.findByText("Early Hero")).toBeInTheDocument();
      fireEvent.click(collapsedFolder());
      await act(async () => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed", characters_count: 2 }); });
      await waitFor(() => expect(screen.queryByText("materials:status.processing")).not.toBeInTheDocument());
      expect(mockGetCharacters).toHaveBeenCalledTimes(1);
      fireEvent.click(collapsedFolder());
      expect(await screen.findByText("Late Hero")).toBeInTheDocument();
      expect(mockGetCharacters).toHaveBeenCalledTimes(2);
      unmount();

      let resolvePendingChars!: (v: unknown[]) => void;
      mockGetCharacters.mockReset()
        .mockImplementationOnce(() => new Promise((r) => { resolvePendingChars = r; }))
        .mockResolvedValueOnce([{ id: "late", name: "Late Hero" }]);
      ({ queryClient } = renderPage(Infinity));
      const pendingFolder = await screen.findByRole("button", { name: /materials:detail.characters/ });
      fireEvent.click(pendingFolder);
      await waitFor(() => expect(pendingFolder.querySelector(".animate-spin")).toBeInTheDocument());
      try {
        await act(async () => { queryClient.setQueryData(["material", "novel-1"], { ...active, status: "completed", characters_count: 1 }); });
        expect(await screen.findByText("Late Hero")).toBeInTheDocument();
      } finally {
        await act(async () => { resolvePendingChars([]); });
      }
      expect(screen.getByText("Late Hero")).toBeInTheDocument();
    });

    it("keeps unaffected expanded folders cached when another stage progresses during processing", async () => {
      const active = { ...referenceMaterial, id: "novel-1", status: "processing", chapters_count: 1, characters_count: 1 };
      mockGet.mockReset().mockResolvedValue(active);
      mockGetTree.mockClear();
      mockGetCharacters.mockClear();

      const { queryClient } = renderPage(Infinity);
      fireEvent.click(await screen.findByRole("button", { name: folderRe("chapters") }));
      fireEvent.click(screen.getByRole("button", { name: folderRe("characters") }));
      await waitFor(() => {
        expect(mockGetTree).toHaveBeenCalledTimes(1);
        expect(mockGetCharacters).toHaveBeenCalledTimes(1);
      });

      // Only chapters_count and updated_at change: chapters refreshes, characters stays cached
      await act(async () => {
        queryClient.setQueryData(["material", "novel-1"], {
          ...active,
          chapters_count: 2,
          updated_at: "2026-01-01T00:00:06Z",
        });
      });

      await waitFor(() => expect(mockGetTree).toHaveBeenCalledTimes(2));
      expect(mockGetCharacters).toHaveBeenCalledTimes(1);
    });

    it("pauses active polling while document is hidden and backs off 3s -> 6s -> 10s when progress is unchanged", async () => {
      vi.useFakeTimers();
      try {
        const unchanged = baseMaterial({
          title: "Slow Novel",
          status: "processing",
          chapters_count: 1,
          updated_at: "2026-01-01T00:00:00Z",
        });
        const advanced = baseMaterial({
          title: "Slow Novel",
          status: "processing",
          chapters_count: 2,
          updated_at: "2026-01-01T00:00:25Z",
        });
        mockGet.mockReset()
          .mockResolvedValueOnce(unchanged) // initial (t=0) -> next at 3s
          .mockResolvedValueOnce(unchanged) // poll 1 (t=3s, unchanged -> backoff 6s)
          .mockResolvedValueOnce(unchanged) // poll 2 (t=9s, unchanged -> backoff 10s)
          .mockResolvedValueOnce(advanced)  // poll 3 (t=19s, changed -> resets to 3s)
          .mockResolvedValue(baseMaterial({ title: "Slow Novel", status: "completed", chapters_count: 2 }));

        renderPage(Infinity);
        await act(async () => { await Promise.resolve(); });
        expect(mockGet).toHaveBeenCalledTimes(1);

        // 3s -> poll 1 fires
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(mockGet).toHaveBeenCalledTimes(2);

        // Backed off to 6s: after 3s more, no poll yet; at +6s total, poll 2 fires
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(mockGet).toHaveBeenCalledTimes(2);
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(mockGet).toHaveBeenCalledTimes(3);

        // Backed off to 10s: after 6s more, no poll yet; at +10s total, poll 3 fires with progress
        await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
        expect(mockGet).toHaveBeenCalledTimes(3);
        await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
        expect(mockGet).toHaveBeenCalledTimes(4);

        // Hide document -> polling pauses completely
        Object.defineProperty(document, "hidden", { configurable: true, value: true });
        await act(async () => {
          document.dispatchEvent(new Event("visibilitychange"));
          await vi.advanceTimersByTimeAsync(30000);
        });
        expect(mockGet).toHaveBeenCalledTimes(4);

        // Returning to visible resumes immediately and completes
        Object.defineProperty(document, "hidden", { configurable: true, value: false });
        await act(async () => {
          document.dispatchEvent(new Event("visibilitychange"));
          await Promise.resolve();
        });
        expect(mockGet).toHaveBeenCalledTimes(5);
      } finally {
        Object.defineProperty(document, "hidden", { configurable: true, value: false });
        vi.useRealTimers();
      }
    });
  });

  describe("Export & surface hierarchy", () => {
    it("exports breakdown as TXT, handles empty export error, and disables export while processing", async () => {
      const { toast } = await import("../../lib/toast");
      const toastSuccessSpy = vi.spyOn(toast, "success").mockImplementation(() => "");
      const toastErrorSpy = vi.spyOn(toast, "error").mockImplementation(() => "");
      mockExportBreakdown.mockResolvedValueOnce({ filename: "九天斩神诀_拆解.txt" });
      mockGet.mockResolvedValueOnce({ ...referenceMaterial, id: "novel-1", title: "九天斩神诀", status: "completed" });

      const { unmount } = renderPage();
      expect(await screen.findByText("九天斩神诀")).toBeInTheDocument();
      const exportButton = screen.getByRole("button", { name: "导出拆解（TXT）" });
      expect(exportButton).toBeEnabled();
      fireEvent.click(exportButton);
      await waitFor(() => {
        expect(mockExportBreakdown).toHaveBeenCalledWith("novel-1", "九天斩神诀");
        expect(toastSuccessSpy).toHaveBeenCalledWith("拆解结果已导出为 TXT 文件");
      });

      mockExportBreakdown.mockRejectedValueOnce(new ApiError(404, "ERR_MATERIAL_EXPORT_EMPTY"));
      fireEvent.click(exportButton);
      await waitFor(() => expect(toastErrorSpy).toHaveBeenCalledWith("This material doesn't have any breakdown content to export yet"));
      unmount();

      mockGet.mockResolvedValueOnce({ ...referenceMaterial, id: "novel-2", title: "拆解中的书", status: "processing" });
      routeState.novelId = "novel-2";
      renderPage();
      expect(await screen.findByText("拆解中的书")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "导出拆解（TXT）" })).toBeDisabled();
    });

    it("aligns detail surface hierarchy, sidebar search placement, typography, and mobile icon export", async () => {
      mockGet.mockResolvedValue({ ...referenceMaterial, title: "山海志" });
      const { unmount } = renderPage();

      const heading = await screen.findByRole("heading", { level: 1, name: "山海志" });
      const header = heading.closest("header")!;
      const aside = screen.getByRole("complementary", { name: "materials:detail.contents" });
      expect(header.className).toContain("bg-[hsl(var(--bg-rail))]");
      expect(aside.className).toContain("bg-[hsl(var(--bg-rail))]");
      expect(screen.getByLabelText("materials:detail.contentLabel").className).toContain("bg-[hsl(var(--bg-canvas))]");
      expect(within(header).queryByPlaceholderText("materials:detail.searchPlaceholder")).not.toBeInTheDocument();
      expect(within(aside).getByPlaceholderText("materials:detail.searchPlaceholder")).toBeInTheDocument();
      expect(screen.getByRole("heading", { level: 2, name: "materials:detail.overview" }).className).not.toContain("heading-display");
      expect(screen.getByRole("button", { name: /打开chapters目录/ }).textContent).not.toContain("·");

      fireEvent.click(screen.getByRole("button", { name: /materials:detail.chapters/ }));
      const chapterBtn = await screen.findByRole("button", { name: /Opening Chapter/ });
      fireEvent.click(chapterBtn);
      expect(chapterBtn).toHaveAttribute("type", "button");
      expect(chapterBtn.className).toContain("bg-[hsl(var(--accent-primary)/0.12)]");
      expect(chapterBtn.querySelector("span.text-\\[hsl\\(var\\(--accent-primary\\)\\)\\]")).toBeTruthy();
      expect((await screen.findByRole("heading", { level: 2, name: "Opening Chapter" })).className).toContain("heading-display");
      expect(screen.getByText("Chapter summary").closest(".material-chapter-summary")?.className).toContain("bg-[hsl(var(--bg-rail))]");
      unmount();

      mediaState.isMobile = true;
      let resolveMobileExport!: (value: { filename: string }) => void;
      mockExportBreakdown.mockReturnValueOnce(new Promise((r) => { resolveMobileExport = r; }));
      const mobileView = renderPage();
      await screen.findByRole("heading", { level: 1, name: "山海志" });
      const mobileExport = screen.getByRole("button", { name: "导出拆解（TXT）" });
      expect(mobileExport.className).toContain("h-11");
      expect(mobileExport.className).toContain("w-11");
      fireEvent.click(mobileExport);
      await waitFor(() => { expect(mobileExport).toBeDisabled(); expect(mobileExport).toHaveAttribute("aria-busy", "true"); });
      await act(async () => { resolveMobileExport({ filename: "山海志_拆解.txt" }); });
      await waitFor(() => { expect(mobileExport).toBeEnabled(); expect(mobileExport).not.toHaveAttribute("aria-busy"); });
      mobileView.unmount();

      mockGet.mockResolvedValueOnce({ ...referenceMaterial, id: "novel-processing", title: "拆解中书籍", status: "processing" });
      routeState.novelId = "novel-processing";
      renderPage();
      await screen.findByRole("heading", { level: 1, name: "拆解中书籍" });
      const disabledExport = screen.getByRole("button", { name: "导出拆解（TXT）" });
      expect(disabledExport).toBeDisabled();
      expect(disabledExport).toHaveAttribute("title", "拆解完成后可导出");
    });
  });
});
