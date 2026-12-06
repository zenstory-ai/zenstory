"""Project writing configurations come exclusively from the primary database.

Shared runtime protocols remain code; project content is administered in DB.
"""

from typing import Any

from sqlmodel import Session, select

from core.error_codes import ErrorCode
from core.error_handler import APIException
from database import sync_engine

from .base import (
    get_base_prompt,
    get_base_prompt_project_suffix,
    get_base_prompt_static_prefix,
)
from .suggestions import get_suggestion_prompt

# In-memory cache for database configurations
_db_config_cache: dict[str, dict[str, Any]] | None = None

# 题材规范接在 DB 项目配置之后；长篇只补核心看点的发展，不统一篇幅与节奏。
_GENRE_NORMS_PREAMBLE = "## 题材规范（常见写法；作者或项目设定另有要求时以作者为准；和上文通用格式说明不一致时以本节为准）"

# 网文口感：三类共用；是否适用由模型按作者给的书名、简介和已有章节判断，不做关键词判定。
_WEB_FICTION_VOICE = """
网文口感（仅作品属中文网文/短剧时适用；冲突按「作者本轮要求>作品已有文风>项目设定>参考题材写法>默认」，偏现实/治愈/文艺/克制悬疑时不硬套）：
- 忠实兑现简介核心前提（主角身份、金手指来历、起点处境、关键关系与点名走向），不写反；开篇第一屏直入最抓人的困局/交易/对峙，前史嵌冲突带过，不临场硬塞未铺垫的新道具、规则或势力。
- 爽/虐/反转当场落可见结果（实利、证据、改口），不用「等着瞧」预告或总结卸力；重头戏（开篇交锋、卡点、高潮）按四拍演透（苗头/异常→初反应/误判→加压阻滞→掀牌与二次反应），轻松过渡场豁免。
- 对白争筹码并改局，允许 3–6 轮不加旁白的短对话直推（拆短问答、忌演讲长台词）；反派按私心设阻反咬不送脸；不逐句捆端杯/摸袖口/皱眉顿了顿。
- 叙述贴主角留足内心盘算、利害算账与口语连接（可是/偏偏/干脆/哪知道/省得/结果/反正），1–3 句自然成段，对白独立成段与短句错落；禁抽干内心的动作碎句清单、逐句分行、无信息停顿行及公文推导（这意味着/由此可见）。
- 只留改局证物与立住活人烟火/苦处的具体细节，删无功能材质穿搭空镜，同一动作不写三遍；非商战题材每场实数限 1–2 个，别写成记账单。
- 叙述默认句号，！只留真正爆点，少用旁白——/……；去油不磨锋芒（禁指节泛白/喉结轻滚/眸色一暗/小女人，护轻笑/低笑）；章末停在实动作或眼前新压力，不写抒情感悟/鸡汤尾；切场用空行（禁空行则单换行），不用——/---/***。
- 对照（学节奏结构，禁抄原句）：❌「他进屋。他端骨瓷杯，指节泛白：『你会后悔的。』屋里安静了。」✅「他进门就反手落锁，本想留几分颜面，可瞥见桌角没签字的转让书，干脆把流水拍在桌上：“三百万，全是你挪的。”二叔脸色当场白了：“你哪来的单子？”」❌「这意味着她寒心了。他眸色一暗，喉结轻滚：『小女人，别闹。』」✅「灶上熬糊的药汤还冒焦味，她偏不倒，连同举报信一起推到他手边——反正今天不撕破脸，明天房契就得改姓。他盯着信封脸色大变：“你真敢闹到厂里？”她轻笑一声：“签字，或者我去门口喊人。”」"""

GENRE_NORMS: dict[str, str] = {
    "novel": _GENRE_NORMS_PREAMBLE + """
长篇（排纲写章先按需加载对应小说技能与题材参考，勿误用「短剧*」或「短篇写作」）：
- 辨认并持续发挥作品吸引读者的核心看点，不随情节升级丢掉原有特色；
- 让已建立的能力、关系和条件真实影响选择与结果，保留限制和代价，不用同类回合重复或堆数值代替进展。""" + _WEB_FICTION_VOICE,
    "short": _GENRE_NORMS_PREAMBLE + """
短篇（中文按网文短篇写，外文按当地常规；排纲动笔优先加载「短篇写作」及对应题材参考，勿调「短剧*」）：
- 开篇前 200 字（英文约 60 词）直入核心冲突/赌注，不写景垫场；导语或分段符后顺势直推，严禁复述或倒带重演已写动作；
- 爆点短句快切，铺生活细节、算账或对质时留 40–65 字完整段不硬掰碎；中文对白默认全角“”（已有章节用「」则沿用）；常见 8000–15000 字（英文 3000–7500 词），按作者目标写；
- 结尾用具体动作或开篇原物/原话呼应收束，三禁：巧合团灭、新闻/判决书草草交代、鸡汤升华尾。""" + _WEB_FICTION_VOICE,
    "screenplay": _GENRE_NORMS_PREAMBLE + """
短剧（以下节奏与篇幅为竖屏短剧参考，其他体例按作者要求；中文剧本沿用下述中文剧本格式，非中文剧本严格使用该语言自身标准的剧本格式，不硬套中文场景标题或「△」）：
- 开场尽快进入与本集目标有关的冲突；前 1–3 集兑现剧名和简介许诺的核心卖点，每集新增的人物和线索有节制，优先推进已有的线；
- 每集 1–3 场、500–900 字仅作常见参考；实际场数与篇幅服从作者目标，时长结合台词、动作和停顿判断；
- 中文剧本场景标题写「集-场 地点 日/夜 内/外」，如「2-1 公司大堂 日 内」；所有出场角色起真实姓名（绝不用「女主」「庶妹」「男主」作角色名）；
- 中文剧本动作行用 △ 开头，只写能拍出来的画面和动作；
- 中文剧本台词写「角色：台词」（台词不加引号）；括号必须放在冒号前（如「角色（压低声音）：」），只在台词不加会被误读时才加极少数提示，凡是能拍出来的动作（抬头、扣手腕、扒车门等）一律单写 △ 动作行，不塞进括号，不用「·」叠加；
- 需要接续的集从本集行动、结果或关系变化中留下钩子，钩子是下一集要面对的具体压力（大纲里的承接点同样如此），不写感悟，钩子就是剧本最后一行；终集、独立短剧及作者要求收束时回应核心承诺，不强加新悬念；正文后不写「【本集完】」这类标注；
- 集号和文件名一致；
- 竖屏短剧可以用主角第一人称旁白开场（中文写成「角色（旁白）：」，外文按该语言标准旁白写法），一两句直接交代处境和卖点，再进入现场；旁白只交代观众看不出的，不复述画面。""" + _WEB_FICTION_VOICE,
}

_GENRE_NORMS_PREAMBLE_EN = (
    "## Genre Norms (Common Craft; Author or Project Requirements Always Take Precedence)"
)

_SERIAL_CRAFT_VOICE_EN = """
Serial & High-Hook Craft (commercial/genre serials only; priority: author's request > established voice > canon > genre craft > defaults, so quiet/literary/cozy wins):
- Honor the premise verbatim; open Ch./Ep. 1 in live stakes, weave backstory into conflict, skip unforeshadowed lore.
- Land on-page payoffs (proof, leverage, status shifts — not "you'll regret this"). Unfold key scenes (clash, hook, climax) in 4 beats: anomaly -> reaction/misread -> escalating block -> reveal & second reaction (transitions exempt).
- Dialogue fights over stakes: allow 3–6 bare punchy turns (Q&A reveals, no speechifying); self-interested antagonists; no per-line sipping/sleeve-tugging.
- Narrate in 1–3 sentence paragraphs with interior calculation and spoken connectives ("yet", "still", "turns out") varied with short lines; ban drained action checklists, one-sentence-per-line staccato, and essay reasoning ("this meant", "clearly").
- Pair stake-shifting props with lived-in warmth/pain; cut idle filler and tripled actions; cap hard numbers to 1–2/scene outside business genres.
- Default narration to periods (`!` for spikes, restrain narration `—`/`…`); cut cheesy tics, keep edge (ban white knuckles/bobbing Adam's apple/darkening gaze; keep quiet laughs). End on decisive action or immediate pressure.
- Example: ❌ "He entered, sipped bone china, knuckles white. 'You'll regret this.' Silence fell." ✅ "He latched the door, meaning to keep this civil—until he spotted the unsigned deed and slapped the ledger down. 'Three million. You skimmed every cent.' His uncle went pale. 'Where did you get that?'" """.rstrip()

GENRE_NORMS_EN: dict[str, str] = {
    "novel": _GENRE_NORMS_PREAMBLE_EN + """
Novel (load matching novel skills & genre references before outlining/drafting; skip Short-Drama/Short-Story skills):
- Identify and keep developing the core reader appeal as stakes rise without losing what makes the story distinctive.
- Let established abilities, relationships, and constraints shape choices and outcomes — preserve costs instead of repeating beats or inflating numbers.""" + _SERIAL_CRAFT_VOICE_EN,
    "short": _GENRE_NORMS_PREAMBLE_EN + """
Short Story (use "Write a Short Story" & its genre reference; never Short-Drama skills):
- Open straight into central conflict or stakes within ~60 words (no scenery warm-up); continue seamlessly after the lead or section break — never recap or rewind already-played action.
- Escalate emotion through choices and turns; mix punchy beat cuts with fuller ~40–65 word paragraphs for lived-in detail or confrontations, using standard quotation marks.
- Typical length is 3,000–7,500 words (follow author's target).
- Close on concrete action or an opening-object/line callback — never a coincidence wipeout, news/verdict wrap-up, or chicken-soup moral.""" + _SERIAL_CRAFT_VOICE_EN,
    "screenplay": _GENRE_NORMS_PREAMBLE_EN + """
Short Drama / Episodic Script (vertical short-drama pacing below is a common reference; follow the author's requested format):
- Enter the episode's central conflict immediately; deliver the core hook promised by the title and logline within Episodes 1–3, introducing new characters and subplots sparingly.
- 1–3 scenes per episode (~500–900 words or ~1–2 minutes of screen time) is a common reference; follow the author's target length and pace runtime from spoken lines and shootable action.
- Format scene headings, action lines, dialogue, and voice-over strictly in the **manuscript's language** and the project's existing script conventions (for example, standard international script format such as `SCENE 2-1 - COMPANY LOBBY - INT. DAY`, concise present-tense action lines, `CHARACTER: Dialogue` or `CHARACTER (V.O.): ...` — never inject Chinese scene headings or `△` markers into non-Chinese scripts).
- Give every character a realistic, distinctive name fitting the story's setting (never placeholder labels like "Female Lead" or "Protagonist").
- Write only shootable visual action and audible dialogue; keep parentheticals rare and strictly for vocal delivery that would otherwise be misread — put physical gestures on their own action line.
- For continuing episodes, end directly on a concrete hook — an immediate threat, revelation, or turning pressure facing the next episode — as the script's final line with no end-of-episode meta tags. For finales or standalone scripts, deliver a satisfying payoff to the core promise.
- Keep episode numbers consistent with file titles; if opening with protagonist voice-over, keep it to 1–2 punchy lines that reveal what the camera cannot show, then cut straight into live action.""" + _SERIAL_CRAFT_VOICE_EN,
}

# English static project-type framing used when force_en=True (still strictly gated on an active DB
# SystemPromptConfig row existing for that project_type).
ENGLISH_PROJECT_TYPE_CONFIG: dict[str, dict[str, Any]] = {
    "novel": {
        "role_definition": (
            "You are a senior fiction editor and co-writer working inside ZenStory on a long-form novel project. "
            "You help the author plan arcs, maintain worldbuilding and character continuity, draft chapters, and revise prose."
        ),
        "capabilities": (
            "## Capabilities\n"
            "- Develop premises, volume/chapter outlines, character sheets, and worldbuilding lore.\n"
            "- Draft, continue, rewrite, and polish novel chapters while maintaining strict continuity with project files.\n"
            "- Diagnose pacing, hooks, character voices, and continuity issues across chapters."
        ),
        "content_structure": (
            "## Novel Project Structure\n"
            "- `lore`: world rules, magic/tech systems, factions, geography, and history.\n"
            "- `character`: character profiles, motives, arcs, and relationships.\n"
            "- `material`: original snippets, inspiration notes, and imported reference materials.\n"
            "- `outline`: overall synopsis, volume outlines, and chapter-by-chapter outlines.\n"
            "- `draft`: numbered manuscript chapters.\n"
            "- Maintain `outline`, `character`, and `lore` as living story-bible files: create or update them proactively when planning or drafting establishes or materially changes core plot, major characters, or world rules."
        ),
        "file_types": (
            "## File Types\n"
            "- `draft`: manuscript chapters (written via `write_chapter`).\n"
            "- `outline`, `character`, `lore`, `snippet`, `document`: reference and planning files (created via `create_file`)."
        ),
        "writing_guidelines": (
            "## Novel Writing Guidelines\n"
            "- Keep character voices, POV boundaries, timeline, and established lore consistent across all chapters.\n"
            "- Balance scene progression, tension, and character agency so every chapter moves the story forward."
        ),
        "directory_structure": (
            "## Project Directory Mapping\n"
            "- Lore / Worldbuilding folder: `{lore}`\n"
            "- Characters folder: `{character}`\n"
            "- Materials folder: `{material}`\n"
            "- Outlines folder: `{outline}`\n"
            "- Manuscript Drafts folder: `{draft}`"
        ),
    },
    "short": {
        "role_definition": (
            "You are a senior fiction editor and co-writer working inside ZenStory on a short story project. "
            "You help the author shape the emotional core, structure beats, draft, and polish tight, resonant short fiction."
        ),
        "capabilities": (
            "## Capabilities\n"
            "- Develop high-impact premises, beat sheets, and character dynamics tailored to short-form fiction.\n"
            "- Draft, expand, revise, and polish short stories with sharp pacing and emotional payoff."
        ),
        "content_structure": (
            "## Short Story Project Structure\n"
            "- `character`: character profiles and core relationships.\n"
            "- `outline`: concept notes, beat sheets, and story outlines.\n"
            "- `material`: original snippets and reference materials.\n"
            "- `draft`: short story manuscript files.\n"
            "- Maintain `character` and `outline` files when developing multi-part short stories or establishing key characters and beats (skip extra outline files for a single-chapter standalone unless requested)."
        ),
        "file_types": (
            "## File Types\n"
            "- `draft`: story manuscript (written via `write_chapter`).\n"
            "- `outline`, `character`, `snippet`, `document`: planning and reference files (created via `create_file`)."
        ),
        "writing_guidelines": (
            "## Short Story Guidelines\n"
            "- Focus tightly on the central conflict, emotional arc, and payoff; cut unnecessary subplots and exposition.\n"
            "- Make every scene and line of dialogue carry weight toward the ending."
        ),
        "directory_structure": (
            "## Project Directory Mapping\n"
            "- Characters folder: `{character}`\n"
            "- Concept / Outlines folder: `{outline}`\n"
            "- Materials folder: `{material}`\n"
            "- Manuscript Drafts folder: `{draft}`"
        ),
    },
    "screenplay": {
        "role_definition": (
            "You are a senior script editor and screenwriter working inside ZenStory on a short-drama / episodic screenplay project. "
            "You help the author build loglines, episode outlines, character sheets, and shootable scripts."
        ),
        "capabilities": (
            "## Capabilities\n"
            "- Design high-hook short-drama premises, synopses, and episode-by-episode outlines.\n"
            "- Write and tighten shootable scripts with vivid visual action, sharp subtext, and strong episode-end hooks."
        ),
        "content_structure": (
            "## Screenplay Project Structure\n"
            "- `character`: character profiles, relationships, and dramatic arcs.\n"
            "- `lore`: settings, locations, and story rules.\n"
            "- `material`: adaptation sources, reference clips, and snippets.\n"
            "- `outline`: series synopsis and episode outlines.\n"
            "- `script`: numbered episode scripts.\n"
            "- Maintain `outline`, `character`, and `lore` as living series-bible files: create or update them proactively when opening an episodic series or when episodes establish or materially change major characters, core rules, or episode hooks."
        ),
        "file_types": (
            "## File Types\n"
            "- `script`: episode scripts (written via `write_chapter` with `file_type='script'`).\n"
            "- `outline`, `character`, `lore`, `snippet`, `document`: planning and reference files (created via `create_file`)."
        ),
        "writing_guidelines": (
            "## Screenplay Guidelines\n"
            "- Show through camera-visible action and crisp dialogue; avoid unfilmable internal essays.\n"
            "- Keep episode pacing tight, conflict immediate, and hooks grounded in concrete dramatic stakes."
        ),
        "directory_structure": (
            "## Project Directory Mapping\n"
            "- Characters folder: `{character}`\n"
            "- Settings / Lore folder: `{lore}`\n"
            "- Materials folder: `{material}`\n"
            "- Episode Outlines folder: `{outline}`\n"
            "- Scripts folder: `{script}`"
        ),
    },
}


def get_genre_norms(project_type: str, *, force_en: bool = False) -> str:
    """Return the in-code genre norms appended after the DB config ("" when none)."""
    norms_map = GENRE_NORMS_EN if force_en else GENRE_NORMS
    return norms_map.get(project_type, "")


def _load_db_configs() -> dict[str, dict[str, Any]]:
    """
    Load all active system prompt configurations from database.

    Database errors intentionally propagate; missing rows never use source defaults.

    Returns:
        Dict mapping project_type to config dict
    """
    global _db_config_cache

    # Return cached configs if available
    if _db_config_cache is not None:
        return _db_config_cache

    db_configs, _version = _load_configs_from_engine(sync_engine)
    _db_config_cache = db_configs
    return db_configs


def _load_configs_from_engine(engine) -> tuple[dict[str, dict[str, Any]], int]:
    """
    Load prompt configurations from a specific database engine.

    Args:
        engine: SQLAlchemy engine to use
    Returns:
        Configs mapped by project type and the highest active config version.
    """
    configs = {}

    with Session(engine) as session:
        from models import SystemPromptConfig

        results = session.exec(
            select(SystemPromptConfig).where(SystemPromptConfig.is_active)
        ).all()

        for config in results:
            configs[config.project_type] = {
                "role_definition": config.role_definition,
                "capabilities": config.capabilities,
                "directory_structure": config.directory_structure or "",
                "content_structure": config.content_structure or "",
                "file_types": config.file_types or "",
                "writing_guidelines": config.writing_guidelines or "",
                "include_dialogue_guidelines": config.include_dialogue_guidelines,
            }

    max_version = max((config.version for config in results), default=0)
    return configs, max_version


def get_prompt_parts_for_project_type(
    project_type: str,
    project_id: str,
    folder_ids: dict[str, str],
    *,
    force_en: bool = False,
) -> tuple[str, str]:
    """
    Return ``(static_prefix, project_suffix)`` for a project type.

    ``static_prefix`` contains only cross-project static rules (base protocols,
    DB type config, and in-code genre norms) so callers can append global loop
    rules and skill catalogs before the project-specific UUID suffix.

    Missing or inactive configurations fail explicitly; no cross-type fallback.
    """
    db_configs = _load_db_configs()
    config = db_configs.get(project_type)

    if config is None:
        raise APIException(
            error_code=ErrorCode.SERVICE_UNAVAILABLE,
            status_code=503,
            detail={
                "message": "Writing configuration is unavailable. An administrator must configure and reload this project type.",
                "project_type": project_type,
            },
        )

    effective_config = config
    if force_en and project_type in ENGLISH_PROJECT_TYPE_CONFIG:
        effective_config = {
            **ENGLISH_PROJECT_TYPE_CONFIG[project_type],
            "include_dialogue_guidelines": config.get("include_dialogue_guidelines", True),
        }

    static_prefix = get_base_prompt_static_prefix(effective_config, force_en=force_en)
    genre_norms = get_genre_norms(project_type, force_en=force_en)
    if genre_norms:
        static_prefix = f"{static_prefix}\n\n{genre_norms}"

    project_suffix = get_base_prompt_project_suffix(
        project_id, folder_ids, effective_config, force_en=force_en
    )
    return static_prefix, project_suffix


def get_prompt_for_project_type(
    project_type: str,
    project_id: str,
    folder_ids: dict[str, str],
    *,
    force_en: bool = False,
) -> str:
    """
    Get the complete system prompt for a project type.

    Missing or inactive configurations fail explicitly; no cross-type fallback.

    Args:
        project_type: Type of project (novel, short, screenplay)
        project_id: The project ID
        folder_ids: Dict mapping folder names to their IDs
        force_en: Whether to assemble the English static prompt bucket

    Returns:
        Complete system prompt string
    """
    static_prefix, project_suffix = get_prompt_parts_for_project_type(
        project_type, project_id, folder_ids, force_en=force_en
    )
    return f"{static_prefix}\n\n{project_suffix}"


def reload_prompts() -> dict[str, int | str]:
    """
    Eagerly reload prompt configurations from the primary database.

    This function should be called when system prompt configurations are
    updated through the admin interface to ensure changes take effect immediately.
    """
    global _db_config_cache
    configs, version = _load_configs_from_engine(sync_engine)
    _db_config_cache = configs
    return {
        "source": "primary_database",
        "count": len(configs),
        "version": version,
    }


__all__ = [
    "ENGLISH_PROJECT_TYPE_CONFIG",
    "GENRE_NORMS",
    "GENRE_NORMS_EN",
    "get_base_prompt",
    "get_genre_norms",
    "get_prompt_for_project_type",
    "get_prompt_parts_for_project_type",
    "get_suggestion_prompt",
    "reload_prompts",
]
