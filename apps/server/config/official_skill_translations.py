"""English names and summaries for official skills, keyed by the stored (Chinese) skill name.

Official skill rows live in the database in Chinese and are matched by name so ids, counters and
user collections stay untouched. Only the name and description shown to English readers change;
the instructions the model loads are not translated. The table follows the live catalog (20 published
official skills) and must change in the same batch as any catalog change (AGENTS.md);
an official skill missing here falls back to its stored text.
"""

OFFICIAL_SKILL_EN: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Continue the Draft",
        "Write long-form prose: a new chapter from the detailed outline, the next stretch after the last "
        "chapter, or an expanded passage or scene. It checks the characters' state, earlier text and any genre "
        "prose notes first, writes in natural paragraphs with clean dialogue and details that matter, and checks "
        "its own work for AI tone afterwards. Use it when you ask to write chapter 5, keep going, expand this "
        "part, or write out a scene or a stretch of dialogue.",
    ),
    "世界观设定": (
        "Build the World",
        "Design or fill in your world: power and training systems, special abilities, system or rebirth rules, "
        "factions and institutions, geography and history, and check the setting for contradictions and holes. "
        "Limits, resources and costs make the setting serve characters' choices instead of piling up lore. Use it "
        "when you ask to build a world, design a power system, or check whether the rules hold together.",
    ),
    "创建大纲": (
        "Create an Outline",
        "Plan the overall outline, volume outlines and chapter-by-chapter outlines, linking goals, obstacles, the "
        "protagonist's choices, costs and consequences into a causal chain, with antagonists who act in their own "
        "interest and twists the earlier text supports. It can draw on genre plot notes, plans only the span you "
        "ask for and writes no prose. Use it when you ask for an outline, what happens next, how to arrange a run "
        "of chapters, or more conflict or a twist.",
    ),
    "创建角色": (
        "Create a Character",
        "Design or deepen characters (protagonists, supporting cast, villains, ensembles and their relationships) "
        "and name people, factions and places. It reads your existing setting and text first and keeps confirmed "
        "facts and each character's voice. Use it when a character feels flat, side characters fade, everyone "
        "sounds the same, or you need names.",
    ),
    "润色修改": (
        "Polish Prose",
        "Fix the language without touching the plot: grammar and unclear references, wordiness and repeated "
        "explanation, flow and rhythm, consistency with the book's style, or the specific edits you name. Use it "
        "when text reads awkwardly, runs long or drifts from the earlier style. For AI tone, use Remove AI Tone.",
    ),
    "节奏控制": (
        "Control Pacing",
        "Diagnose and adjust the speed, density and tension of a chapter or passage: find where it drags, pads, "
        "stays flat, holds back too long or underdelivers at the climax, then propose cutting, expanding, moving "
        "or adding breathing room. A diagnosis is a report only; files change when you ask. Use it when the "
        "pacing feels too slow, too fast or tiring to read.",
    ),
    "钩子设计": (
        "Design Hooks",
        "Design hooks at chapter ends, chapter openings or inside a passage that make readers want to keep going: "
        "pay off this chapter's result first, then grow the next pressure out of it, choosing the kind of hook "
        "by the chapter's mood and the story's stage. Quiet or literary endings don't get a forced cliffhanger. "
        "Use it when an ending falls flat, an opening doesn't grab, or you want suspense here.",
    ),
    "开头生成": (
        "Write an Opening",
        "Write, diagnose or rewrite an opening: a novel's first chapter or first three chapters, a short story's "
        "opening, or a short drama's first episode, with a title and blurb if you like. It starts from the "
        "story's promise and the character's present situation, without forcing a twist into the first lines. "
        "Use it when you need a first chapter, a stronger hook, or title and blurb ideas.",
    ),
    "短篇写作": (
        "Write a Short Story",
        "Take a short story from idea to finished draft: settle the feeling and appeal readers should leave "
        "with, build the core frame and a section outline, then write in batches with natural rhythm and "
        "concrete payoffs and check the result, saving each step to project files and waiting for your go-ahead. "
        "Use it when you want a short story, a piece to submit, an outline for one, or a check of a finished short.",
    ),
    "去AI味": (
        "Remove AI Tone",
        "Find and remove real AI tone in your prose at three levels (story logic, narration and language): "
        "bureaucratic phrasing, hollow closing lines, action-list fragments, filler props and scenery, "
        "outline-copying and meta words, while keeping genre conventions and honest emotion. Checking only gives "
        "a report; asking for changes makes targeted replacements. Works for novels, short stories and short-drama "
        "scripts. Use it when text feels AI-written or formulaic, or when you paste an AI-detection report.",
    ),
    "章节审稿": (
        "Chapter Continuity Review",
        "Read-only fault-finding review of a chapter or passage: it looks for problems instead of praising, "
        "checking characters acting out of character, continuity of timeline, injuries, items and point of view, "
        "outline beats copied flatly or passed without resistance, twists the earlier text doesn't support, and "
        "real AI tone. Each issue comes with its location and a minimal fix; files change only when you ask. Use "
        "it when you want a chapter reviewed, checked for continuity, or critiqued before moving on.",
    ),
    "短剧改编分析": (
        "Short-Drama Adaptation Analysis",
        "Before adapting a novel, web serial, old draft or your project's world into a short drama: rank the "
        "payoff moments by what viewers get, judge passage by passage what goes straight on screen, what needs "
        "another device and what only works on the page, set an adaptation contract (fixed, swappable, cuttable, "
        "undecided) and compare openings for episode 1. Use it when you ask whether a story can become a short "
        "drama, or want its selling points and opening hook.",
    ),
    "短剧故事概要生成": (
        "Short-Drama Synopsis",
        "Develop a short drama's story and synopsis, adapted or original: compare a few directions built on "
        "different mechanisms, then settle the conflict engine, why viewers side with the protagonist, and the "
        "limits and cost of any special power or rebirth, and write a synopsis sized to the episode count with "
        "the pressure between characters. Use it when you ask for a synopsis, an overall outline or a few "
        "directions to choose from.",
    ),
    "短剧分集集纲生成": (
        "Short-Drama Episode Outlines",
        "Break a short drama's synopsis or overall outline into episode outlines: each episode's starting state, "
        "goal and opposition, turn, payoff, outgoing pressure and handoff facts, with the hook growing out of "
        "that episode's result. It compares three openings for episode 1 and plans paywall episodes when you "
        "name them. Use it when you ask to split the story into episodes or continue with the next batch.",
    ),
    "短剧剧本正文生成": (
        "Write Short-Drama Episodes",
        "Turn short-drama episode outlines into shootable scripts, or revise a script from review notes or your "
        "comments: scene headings, action, dialogue and narration, voice-over, sound effects and on-screen text. "
        "The first beat is the hook, what can be acted is not said, and runtime is estimated from speech and "
        "action. Use it when you ask for an episode script, the next episode, or tighter dialogue or pacing.",
    ),
    "场景描写": (
        "Scene Description",
        "Make setting, sensory details and spatial layout serve the viewpoint character's goal, actions and "
        "emotional shift instead of decorative scenery.",
    ),
    "代入感强化": (
        "Deepen Immersion",
        "Build emotional engagement through what characters value, their concrete predicament and active choices "
        "rather than forcing reader sympathy.",
    ),
    "对话生成": (
        "Write Dialogue",
        "Craft action-driven dialogue shaped by character motives, relationships and information gaps while "
        "keeping each character's voice distinct.",
    ),
    "反转设计": (
        "Design Twists",
        "Shift a character's plan or reframe earlier actions, relationships and facts using planted evidence "
        "instead of sudden out-of-nowhere identity reveals.",
    ),
    "冲突设计": (
        "Design Conflict",
        "Build conflict from incompatible goals, information gaps and painful trade-offs that drive character "
        "action rather than simply escalating stronger enemies.",
    ),
}

OFFICIAL_SKILL_ZH_TW: dict[str, tuple[str, str]] = {
    "续写正文": ("續寫正文", "撰寫長篇小說正文：依細綱寫新章節、銜接前文續寫，或擴寫場景與對白，並自我檢查文風與連貫性。"),
    "世界观设定": ("世界觀設定", "設計或補齊世界觀：力量體系、特殊能力、勢力與制度、地理與歷史，並檢查規則漏洞與代價。"),
    "创建大纲": ("建立大綱", "規劃總大綱、分卷大綱與章節細綱，串聯目標、阻礙、抉擇與後果，不寫正文。"),
    "创建角色": ("建立角色", "設計或深化主角、配角、反派與人物關係，保持既有設定與各角色獨特口吻。"),
    "润色修改": ("潤飾修改", "在不改動劇情的前提下修正語病、指代不明、囉嗦重複與文風漂移。"),
    "节奏控制": ("節奏控制", "診斷並調整章節或段落的速度、密度與張力，找出拖沓、平淡或高潮不足之處。"),
    "钩子设计": ("鉤子設計", "設計章末、章首或段落內的懸念與鉤子，先兌現本章結果，再自然生出下一層壓力。"),
    "开头生成": ("開頭生成", "撰寫、診斷或重寫長篇黃金三章、短篇開頭或短劇第一集，附書名與簡介建議。"),
    "短篇写作": ("短篇寫作", "從靈感一路完成短篇成稿：定下情緒落點、核心框架與分段大綱，分批寫作並檢查。"),
    "去AI味": ("去AI味", "從故事邏輯、敘事與語言三層清除套話與 AI 腔，同時保留題材韻味與真實情緒。"),
    "章节审稿": ("章節審稿", "只讀找碴審稿：檢查人設跑偏、時間線與道具連貫性、平鋪直敘與真實 AI 腔。"),
    "短剧改编分析": ("短劇改編分析", "評估小說或草稿改編短劇的看點排序、畫面化方案、改編契約與第一集開篇。"),
    "短剧故事概要生成": ("短劇故事概要生成", "構思原創或改編短劇的衝突引擎、人物張力與整體故事概要。"),
    "短剧分集集纲生成": ("短劇分集集綱生成", "將短劇故事概要拆成逐集集綱，寫清每集的起手狀態、轉折、爽點與下集鉤子。"),
    "短剧剧本正文生成": ("短劇劇本正文生成", "將短劇分集集綱寫成可拍攝的劇本正文，或依意見精修台詞與節奏。"),
    "场景描写": ("場景描寫", "讓環境、感官與空間關係服務視角人物的目標、行動和情緒變化。"),
    "代入感强化": ("代入感強化", "用人物珍視的事物、具體處境和主動選擇建立情感參與，而非強迫讀者共情。"),
    "对话生成": ("對話生成", "用人物目的、關係和知識差生成有行動效果的對白，保持可辨認聲線。"),
    "反转设计": ("反轉設計", "用已有證據改變人物方案，或重釋已有行為、關係與事實，避免臨時身分翻牌。"),
    "冲突设计": ("衝突設計", "從不相容目標、資訊落差與選擇代價設計衝突，推動人物行動而非單純升級敵人。"),
}


def localized_skill_text(
    *, source: str | None, name: str, description: str | None, language: str | None
) -> tuple[str, str | None]:
    """(name, description) for the reader: Traditional Chinese for zh-TW/HK/Hant, English for all non-Chinese readers."""
    if source != "official":
        return name, description
    lang = (language or "").strip().replace("_", "-").lower()
    if not lang:
        return name, description
    if lang in {"zh-tw", "zh-hk", "zh-mo", "zh-hant"} or lang.startswith(("zh-hant-", "zh-tw-", "zh-hk-", "zh-mo-")):
        tw = OFFICIAL_SKILL_ZH_TW.get(name.strip())
        return tw if tw else (name, description)
    if lang.startswith("zh"):
        return name, description
    english = OFFICIAL_SKILL_EN.get(name.strip())
    return english if english else (name, description)


def official_names_matching(search: str, language: str = "en") -> list[str]:
    """Stored names of official skills whose localized name or summary contains the search text."""
    needle = search.strip().lower()
    if not needle:
        return []
    lang = (language or "").strip().replace("_", "-").lower()
    catalog = (
        OFFICIAL_SKILL_ZH_TW
        if lang in {"zh-tw", "zh-hk", "zh-mo", "zh-hant"}
        or lang.startswith(("zh-hant-", "zh-tw-", "zh-hk-", "zh-mo-"))
        else OFFICIAL_SKILL_EN
    )
    return [
        stored
        for stored, (localized_name, localized_description) in catalog.items()
        if needle in localized_name.lower() or needle in localized_description.lower()
    ]
