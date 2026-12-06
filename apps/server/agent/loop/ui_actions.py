"""Structured UI action contracts for single-loop agent turns.

Follows AGENTS.md "Agent semantic decisions": UI buttons send an explicit,
Pydantic-validated ``ui_action`` scoped strictly to the current request rather
than relying on natural-language keyword matching. Instructions are injected
into this turn's ``<turn_context>`` only — never into the static system prompt,
so cross-turn prompt-cache prefixes stay intact.
"""

from __future__ import annotations

from typing import Literal

from sqlmodel import Session, select

UIAction = Literal["natural_polish"]
UI_ACTION_NATURAL_POLISH: UIAction = "natural_polish"
OFFICIAL_NATURAL_POLISH_SKILL_NAME = "去AI味"

# Single fallback editorial method used only when the official "去AI味" row is
# absent from the database (e.g. an unseeded local/test database). When the
# approved official PublicSkill row exists, its stored instructions are the
# single authoritative source of truth and are loaded directly without
# requiring UserAddedSkill.
DEFAULT_NATURAL_POLISH_METHOD_ZH = """
给目标文本去AI味：表达自然，笔墨有重心，故事有依据。通读目标范围后按三层检查，只改具体阅读问题，没问题的文字原样保留；不以换词量、删改比或检测分衡量完成度。

1. 故事依据与信息边界
- 沿人物行动核对因果、条件与知情边界，只修可核实的指代、主体、时序笔误并接回已有因果；缺资料处不擅编动机/证据，不靠「他终于被打动」补因果，不提前剧透。

2. 叙事用笔与详略
- 篇幅落在关键选择、交锋、判断变化与情绪抵达；压缩机械过场、细纲照搬/零阻力走过场（只压并指出，不擅编新事件）与重复情绪标签；保护立住空间、声口、活人烟火与关系的细节。
- 对白、叙述、心理协同推进，不把内心活动一律改成身体反应。

3. 表达分级治理（Tier 1 必改 vs Tier 2 保护）
- Tier 1 真AI腔（必改）：抽干内心与口语连接的电报动作碎句清单；句号/跨行「不是A。是B。」、「没有X没有Y只有Z」、「声音不大却…」；公文推导与 PPT 名词台词串烧；无功能摆设（骨瓷/紫檀/黄铜/玻璃幕墙/咖啡机嗡鸣、逐句捆小动作）；油腻套词（指节泛白/喉结滚/眸色一暗）；空洞鸡汤哲理尾；正文工程元词（本章/伏笔/节拍）。
- Tier 2 有效网感（保护，勿误杀）：口语因果连接（可是/偏偏/哪知道）、准确直抒情绪、「轻笑/低笑」、短篇直入冲突钩子、第一人称吐槽审判、围观反应与功能性停顿。绝不靠硬加微动作或穿搭空镜造真人感，也不为去总结凭空添画面。

内容保真：
- 事实、伏笔、因果、人物关系、情绪与有效信息全保；人名称谓、数字、时间、事件经过、台词意思与说话人、原有引号体例（""/“”/「」）及语言均不变。
""".strip()

DEFAULT_NATURAL_POLISH_METHOD_EN = """
Remove AI tone from the target text: natural expression, clear narrative focus, grounded story logic. Read the target span, inspect the three layers below, and revise only concrete reading problems; leave effective writing unchanged. Do not measure completion by word swaps, cut ratio, or detection scores.

1. Story logic and information boundaries
- Trace each character's actions, causes, conditions, and who learns what when. Fix only verifiable reference, subject, or timeline slips and reconnect existing causes.
- Where context is missing, never invent motives, evidence, or bridge phrases ("he was finally persuaded"), and never reveal withheld suspense early.

2. Narrative focus and detail allocation
- Put weight on the key choice, confrontation, shift in judgment, relationship, or emotional arrival.
- Compress mechanical transitions, outline-copying/zero-resistance beats (compress and flag; never invent new events), item-by-item inventories, and repeated emotion labels; protect details that ground space, voice, lived-in warmth, and resonance.
- Let dialogue, narration, and direct thought work together without mechanically turning every thought into a bodily tic.

3. Tiered prose revision (Tier 1 Rewrite vs Tier 2 Protect)
- Tier 1 real AI tone (must rewrite): camera-report telegraphic action lists stripped of interiority and connectives; period/line-broken "Not A. It was B.", "no X, no Y, only Z", and "voice low yet undeniable"; bureaucratic/PPT-noun dialogue; idle prop stickers (bone china, rosewood, brass, glass curtain wall, humming coffee machine) and per-line micro-actions; cheesy/melodramatic clichés (white knuckles, bobbing Adam's apple, darkening gaze); hollow chicken-soup/philosophical endings; meta-words ("this chapter", "foreshadowing", "beat") in prose.
- Tier 2 legitimate voice (protect — do NOT sanitize away): colloquial connectives ("yet", "still", "turns out"), accurate direct emotion, quiet/low laughs, short-story direct-conflict hooks, sharp first-person roasts or judgment, crowd reactions, and functional pauses. Never fake a human touch by bolting on micro-actions or outfit/scenery filler, and never invent gestures or images just to replace a cut summary.

Fidelity:
- Lose no effective content: facts, foreshadowing, causation, choices, relationships, emotional continuity, and theme must survive revision.
- Preserve all names, places, numbers, timeline, events, dialogue meaning and speakers, existing quotation mark style, and the manuscript's language.
""".strip()

SCREENPLAY_POLISH_RULES_ZH = """
短剧剧本格式保护（剧本稿件必须严格遵守）：
- 以「△」开头的动作/画面行：必须保留行首的「△」，不得整行删除，只改这一行里的 AI 腔；
- 场景标题行（如「第3集 重逢」「【场2】医院走廊 · 夜 · 内」）和「人物：」行：一字不改；
- 「角色：台词」「角色（神态）：台词」格式的台词行：角色名、括号与冒号原样保留，不得整行删除，只改冒号后方台词里的 AI 腔；
- 不得把动作行改成台词，也不得把台词改成动作行或小说叙述。
""".strip()

SCREENPLAY_POLISH_RULES_EN = """
Short-drama script format preservation (strictly required for screenplay files):
- Action lines starting with "△": keep the leading "△" and never delete the line; only fix AI tone inside it.
- Scene headings (e.g. "Episode 3", "[Scene 2] Hospital corridor · Night · Int.") and "Characters:" / "人物：" lines: leave completely untouched.
- Dialogue lines in "Name: line" or "Name (manner): line" form: keep the speaker name, parentheses, and colon intact, never delete the line, and only revise AI tone in the spoken line after the colon.
- Never turn an action line into dialogue or dialogue into an action line or prose narration.
""".strip()


def resolve_official_natural_polish_skill(session: Session):
    """Load the approved official '去AI味' PublicSkill row without requiring UserAddedSkill."""
    from models import PublicSkill

    return session.exec(
        select(PublicSkill)
        .where(
            PublicSkill.source == "official",
            PublicSkill.status == "approved",
            PublicSkill.name == OFFICIAL_NATURAL_POLISH_SKILL_NAME,
        )
        .order_by(PublicSkill.updated_at.desc(), PublicSkill.id)
        .limit(1)
    ).first()


def resolve_official_natural_polish_instructions(session: Session) -> str | None:
    """Load the approved official '去AI味' skill instructions without requiring UserAddedSkill."""
    skill = resolve_official_natural_polish_skill(session)
    if skill is None:
        return None
    text = (skill.instructions or "").strip()
    return text or None


def build_ui_action_turn_section(
    session: Session,
    *,
    ui_action: UIAction,
    force_en: bool,
    focus_file_id: str | None,
    focus_file_title: str | None,
    focus_file_type: str | None,
    has_selected_text: bool,
) -> list[str]:
    """Build the per-turn `<turn_context>` section for a validated structured UI action."""
    if ui_action != UI_ACTION_NATURAL_POLISH or not focus_file_id:
        return []

    official_instructions = resolve_official_natural_polish_instructions(session)
    method_text = official_instructions or (
        DEFAULT_NATURAL_POLISH_METHOD_EN if force_en else DEFAULT_NATURAL_POLISH_METHOD_ZH
    )
    is_script = focus_file_type == "script"
    title_label = (focus_file_title or "").strip() or focus_file_id

    if force_en:
        scope_rule = (
            "- **Scope (selected passage only)**: the author highlighted a specific passage (`Selected text`). "
            "Edit ONLY within that selected passage and leave every character outside the selection completely untouched."
            if has_selected_text
            else "- **Scope (full open file)**: no passage was selected, so polish the entire current open file in place."
        )
        screenplay_block = (
            ["", SCREENPLAY_POLISH_RULES_EN]
            if is_script
            else ["", f"If the target text is a short-drama script, also obey:\n{SCREENPLAY_POLISH_RULES_EN}"]
        )
        return [
            "",
            "## Current UI Action: Remove AI Tone (`ui_action=natural_polish`)",
            "",
            f"Target file: `{title_label}` (id={focus_file_id}). This action applies to this turn only.",
            "",
            "### Authoritative Method",
            "",
            method_text,
            *screenplay_block,
            "",
            "### Execution Rules (Strictly Required)",
            scope_rule,
            "- **Use a single batched `edit_file` call**: apply localized paragraph-level `replace` edits on the target file in one batched `edit_file` call whenever possible.",
            "- **Do NOT call `write_chapter`** to rewrite the whole chapter or replace the whole file.",
            "- **Do NOT call `load_skill`** for Remove AI Tone / 去AI味 — the authoritative method is already provided above.",
            "- **Do NOT run unnecessary `read_files` / `search_files`**: the full text of the focus file is already in `<turn_context>` above; only read or search another file if a specific cross-chapter fact genuinely requires checking.",
            "- **Zero-change rule**: if the target text has no concrete AI-tone problems worth fixing, do NOT call `edit_file` and do NOT make cosmetic or punctuation-only edits; briefly explain to the author that the text already reads naturally and no changes were made.",
            *(
                []
                if is_script
                else [
                    "- **Tier 1 zero-residue floor**: whenever the target contains drained telegraphic action checklists, idle prop stickers (bone china, rosewood, glass curtain wall, humming coffee machine), cheesy/deadpan tics (white knuckles, didn't look up, voice low yet undeniable, darkening gaze, sipping/table-tapping), \"Not A. It was B.\" / \"no X, no Y, only Z\", or chicken-soup morals, merge and rewrite them into flowing prose with spoken connectives and real reactions while preserving valid colloquial voice, quiet laughs, and sharp hooks."
                ]
            ),
            *(
                [
                    "- **Language fence**: the authoritative method above is written in Chinese; apply only the methodology and produce all replies and edits strictly in the manuscript's / author's language."
                ]
                if official_instructions
                else []
            ),
        ]

    scope_rule = (
        "- **修改范围（仅限选区）**：作者选中了特定片段（见下方「选中的文本」）。**只允许修改选区内的文字**，选区之外的正文一字不动。"
        if has_selected_text
        else "- **修改范围（整章原地润色）**：作者未选中局部片段，直接对当前打开的焦点文件整篇原地去AI味。"
    )
    screenplay_block = (
        ["", SCREENPLAY_POLISH_RULES_ZH]
        if is_script
        else ["", f"若当前稿件包含或属于短剧剧本，同样必须遵守：\n{SCREENPLAY_POLISH_RULES_ZH}"]
    )
    return [
        "",
        "## 本轮界面动作：去AI味（`ui_action=natural_polish`）",
        "",
        f"目标文件：《{title_label}》（id={focus_file_id}）。本动作仅作用于这一轮，不延续到后续消息。",
        "",
        "### 去AI味方法",
        "",
        method_text,
        *screenplay_block,
        "",
        "### 执行要求（必须遵守）",
        scope_rule,
        "- **优先单次批量 `edit_file`**：用一次包含多处逐段定位 `replace` 的 `edit_file` 完成目标文件的局部改写，减少往返轮次。",
        "- **禁止调用 `write_chapter` 整章重写**，也不要把整篇正文作为单条 replace 整份覆盖。",
        "- **不要调用 `load_skill` 加载「去AI味」**：权威方法已在上方给出。",
        "- **不要做非必要的 `read_files` / `search_files`**：当前焦点文件的全文已在上方 `<turn_context>` 中，除非确有必要核对跨章人物/设定事实，否则直接基于当前全文改稿。",
        "- **无改动不强改**：如果三层检查后没有具体阅读问题，**不要调用 `edit_file`**，也不要为了制造差异改标点或换同义词；直接简短告知作者这段已经比较自然、原文未做改动。",
        *(
            []
            if is_script
            else [
                "- **Tier 1 零残留底线**：凡出现抽干内心的电报碎句清单、闲置材质摆设（骨瓷/紫檀/玻璃幕墙/咖啡机嗡鸣）、面瘫油腻套词（指节泛白/没抬头/声音不大却/眸色一暗/喉结滚/端杯敲桌）、「不是…而是…/没有…没有…只有…」与鸡汤尾，务必合并或改写为带口语因果（可是/偏偏/干脆/结果/反正）与真实反应的自然段落；同时保护有效口语因果、「轻笑/低笑」与短篇直入钩子。"
            ]
        ),
    ]
