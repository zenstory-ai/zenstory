"""单循环 agent 一轮里用到的收尾说明、插话追加轮提示、正文字数与事件整理。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from agent.constants import CONTENT_FILE_TYPES
from agent.core.author_facing_text import (
    AgentTextShaper,
    format_localized_titles,
    resolve_copy_language,
)
from agent.core.workflow_events import StreamEvent, StreamEventType
from agent.runtime.guards.events import parse_mcp_tool_payload
from utils.logger import get_logger
from utils.text_metrics import count_words

if TYPE_CHECKING:
    from agent.tools.tool_context import AgentRequestContext

logger = get_logger(__name__)

# 插话追加轮提示：Phase 1 原生运行时在工具边界消费运行期间到达的 steering 后
# 暂存进 pending_steering，由外层单循环在 run 结束后补一轮使其在本请求内生效；
# 引导内容本身已作为用户消息追加进会话历史，这里只引导模型去看它。
STEERING_FOLLOWUP_CONTEXT = (
    "[系统提醒] 用户在生成过程中发来了新的引导消息（见对话历史末尾的用户消息）。"
    "请在已完成工作的基础上按用户最新引导继续调整或补充；"
    "如果引导无需改动已完成内容，请简要回应说明。"
)
STEERING_FOLLOWUP_CONTEXT_EN = (
    "[System note] The author sent a new steering message while this round was running "
    "(see the latest user message at the end of the conversation history). "
    "Build on the work already completed to adjust or supplement according to the author's latest instruction; "
    "if no changes to completed work are needed, respond briefly to acknowledge. Keep the author's language."
)


WRAP_UP_TEXT = "\n\n这一轮的时间快用完了，先停在这里；回复「继续」我接着做。"
WRAP_UP_TEXT_EN = "\n\nThis round is almost out of time, so I'm stopping here. Reply \"continue\" and I'll pick it up."
# 今天的 AI 消息已经用完（本轮已计入）：回复「继续」发不出去，只说停在哪里；恢复时间由前端额度卡给出。
WRAP_UP_TEXT_NO_MESSAGES_LEFT = "\n\n这一轮的时间快用完了，先停在这里，已经写好的内容都保留了。"
WRAP_UP_TEXT_NO_MESSAGES_LEFT_EN = "\n\nThis round is almost out of time, so I'm stopping here; everything written so far is kept."
# 正文已落库、回复停在 </file> 上且待办仅剩常规自查时撞上收尾：如实告知已保存，不发暂停卡也不叫作者回复「继续」。
WRAP_UP_SELF_CHECK_SKIPPED_TEXT = "\n\n{named}已保存；这一轮时间快到了，没有再做一轮自查。"
WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK = "\n\n正文已保存；这一轮时间快到了，没有再做一轮自查。"
WRAP_UP_SELF_CHECK_SKIPPED_TEXT_EN = (
    "\n\n{named} saved; this round ran short of time before an extra self-check pass."
)
WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK_EN = (
    "\n\nThe text is saved; this round ran short of time before an extra self-check pass."
)

_WRAP_UP_TEXT_BY_LANG: dict[str, str] = {
    "zh": WRAP_UP_TEXT,
    "zh-TW": "\n\n這一輪的時間快用完了，先停在這裡；回覆「繼續」我接著做。",
    "en": WRAP_UP_TEXT_EN,
    "id": '\n\nWaktu putaran ini hampir habis, jadi saya berhenti di sini dulu. Balas "lanjut" agar saya meneruskannya.',
    "pt": '\n\nO tempo desta rodada está quase acabando, então vou parar por aqui. Responda "continuar" para eu prosseguir.',
    "es": '\n\nSe está acabando el tiempo de esta ronda, así que me detengo aquí. Responde "continuar" y seguiré.',
    "ja": "\n\nこのターンの制限時間が近づいたため、いったんここで止めます。「続けて」と返信いただければ再開します。",
    "ko": '\n\n이번 턴의 시간이 거의 다 되어 여기서 멈출게요. "계속"이라고 답장해 주시면 이어서 진행할게요.',
    "vi": '\n\nLượt này sắp hết thời gian nên tôi tạm dừng tại đây. Hãy nhắn "tiếp tục" để tôi làm tiếp.',
}
_WRAP_UP_NO_MESSAGES_BY_LANG: dict[str, str] = {
    "zh": WRAP_UP_TEXT_NO_MESSAGES_LEFT,
    "zh-TW": "\n\n這一輪的時間快用完了，先停在這裡，已經寫好的內容都保留了。",
    "en": WRAP_UP_TEXT_NO_MESSAGES_LEFT_EN,
    "id": "\n\nWaktu putaran ini hampir habis, jadi saya berhenti di sini; semua yang sudah ditulis tetap tersimpan.",
    "pt": "\n\nO tempo desta rodada está quase acabando, então vou parar por aqui; tudo o que foi escrito até agora foi mantido.",
    "es": "\n\nSe está acabando el tiempo de esta ronda, así que me detengo aquí; todo lo escrito hasta ahora se conserva.",
    "ja": "\n\nこのターンの制限時間が近づいたため、いったんここで止めます。これまでに書いた内容はすべて保持されています。",
    "ko": "\n\n이번 턴의 시간이 거의 다 되어 여기서 멈출게요. 지금까지 작성한 내용은 모두 그대로 보존됐어요.",
    "vi": "\n\nLượt này sắp hết thời gian nên tôi tạm dừng tại đây; toàn bộ nội dung đã viết đều được giữ lại.",
}
_WRAP_UP_SELF_CHECK_SKIPPED_BY_LANG: dict[str, str] = {
    "zh": WRAP_UP_SELF_CHECK_SKIPPED_TEXT,
    "zh-TW": "\n\n{named}已儲存；這一輪時間快到了，沒有再做一輪自我檢查。",
    "en": WRAP_UP_SELF_CHECK_SKIPPED_TEXT_EN,
    "id": "\n\n{named} telah disimpan; waktu putaran ini hampir habis sehingga pemeriksaan mandiri tambahan dilewati.",
    "pt": "\n\nAlterações salvas em {named}; o tempo desta rodada estava quase no fim antes de uma revisão extra.",
    "es": "\n\nCambios guardados en {named}; el tiempo de esta ronda se agotó antes de hacer una autorrevisión adicional.",
    "ja": "\n\n{named}を保存しました。このターンの制限時間が近づいたため、追加の自己チェックは省略しました。",
    "ko": "\n\n{named} 내용을 저장했어요. 이번 턴 시간이 부족해 추가 자체 점검은 생략했어요.",
    "vi": "\n\nĐã lưu {named}; lượt này sắp hết thời gian nên bỏ qua bước tự kiểm tra bổ sung.",
}
_WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK_BY_LANG: dict[str, str] = {
    "zh": WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK,
    "zh-TW": "\n\n正文已儲存；這一輪時間快到了，沒有再做一輪自我檢查。",
    "en": WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK_EN,
    "id": "\n\nNaskah telah disimpan; waktu putaran ini hampir habis sehingga pemeriksaan mandiri tambahan dilewati.",
    "pt": "\n\nO texto foi salvo; o tempo desta rodada estava quase no fim antes de uma revisão extra.",
    "es": "\n\nEl texto se guardó; el tiempo de esta ronda se agotó antes de hacer una autorrevisión adicional.",
    "ja": "\n\n本文を保存しました。このターンの制限時間が近づいたため、追加の自己チェックは省略しました。",
    "ko": "\n\n본문을 저장했어요. 이번 턴 시간이 부족해 추가 자체 점검은 생략했어요.",
    "vi": "\n\nNội dung đã được lưu; lượt này sắp hết thời gian nên bỏ qua bước tự kiểm tra bổ sung.",
}
_COLLAB_CAP_NAMED_CONTINUE: dict[str, str] = {
    "zh": "\n\n本轮已保存{named}；已达到单轮连续运行上限（{max_runs} 次），先停在这里。回复「继续」我接着完成剩余部分。",
    "zh-TW": "\n\n本輪已儲存{named}；已達到單輪連續執行上限（{max_runs} 次），先停在這裡。回覆「繼續」我接著完成剩餘部分。",
    "en": '\n\nSaved {named}; reached the per-round run limit ({max_runs}), so I\'m stopping here. Reply "continue" and I\'ll finish the rest.',
    "id": '\n\n{named} telah disimpan; batas eksekusi per putaran ({max_runs}) tercapai, jadi saya berhenti di sini. Balas "lanjut" untuk menyelesaikan sisanya.',
    "pt": '\n\nSalvei {named}; o limite de execuções por rodada ({max_runs}) foi atingido, então vou parar por aqui. Responda "continuar" para eu concluir o restante.',
    "es": '\n\nCambios guardados en {named}; se alcanzó el límite de ejecuciones por ronda ({max_runs}), así que me detengo aquí. Responde "continuar" para terminar el resto.',
    "ja": "\n\n{named}を保存しました。このターンの連続実行上限（{max_runs}回）に達したため、ここで止めます。「続けて」と返信いただければ残りを進めます。",
    "ko": '\n\n{named} 내용을 저장했어요. 한 턴 연속 실행 상한({max_runs}회)에 도달해 여기서 멈출게요. "계속"이라고 답장해 주시면 나머지를 마무리할게요.',
    "vi": '\n\nĐã lưu {named}; đã đạt giới hạn số bước xử lý trong một lượt ({max_runs}) nên tôi tạm dừng tại đây. Hãy nhắn "tiếp tục" để tôi hoàn thành phần còn lại.',
}
_COLLAB_CAP_NAMED_NO_LEFT: dict[str, str] = {
    "zh": "\n\n本轮已保存{named}；已达到单轮连续运行上限（{max_runs} 次），先停在这里。",
    "zh-TW": "\n\n本輪已儲存{named}；已達到單輪連續執行上限（{max_runs} 次），先停在這裡。",
    "en": "\n\nSaved {named}; reached the per-round run limit ({max_runs}), so I'm stopping here.",
    "id": "\n\n{named} telah disimpan; batas eksekusi per putaran ({max_runs}) tercapai, jadi saya berhenti di sini.",
    "pt": "\n\nSalvei {named}; o limite de execuções por rodada ({max_runs}) foi atingido, então vou parar por aqui.",
    "es": "\n\nCambios guardados en {named}; se alcanzó el límite de ejecuciones por ronda ({max_runs}), así que me detengo aquí.",
    "ja": "\n\n{named}を保存しました。このターンの連続実行上限（{max_runs}回）に達したため、ここで止めます。",
    "ko": "\n\n{named} 내용을 저장했어요. 한 턴 연속 실행 상한({max_runs}회)에 도달해 여기서 멈출게요.",
    "vi": "\n\nĐã lưu {named}; đã đạt giới hạn số bước xử lý trong một lượt ({max_runs}) nên tôi tạm dừng tại đây.",
}
_COLLAB_CAP_EMPTY_CONTINUE: dict[str, str] = {
    "zh": "\n\n本轮已达到单轮连续运行上限（{max_runs} 次），先停在这里。回复「继续」我接着完成剩余部分。",
    "zh-TW": "\n\n本輪已達到單輪連續執行上限（{max_runs} 次），先停在這裡。回覆「繼續」我接著完成剩餘部分。",
    "en": '\n\nReached the per-round run limit ({max_runs}), so I\'m stopping here. Reply "continue" and I\'ll finish the rest.',
    "id": '\n\nBatas eksekusi per putaran ({max_runs}) tercapai, jadi saya berhenti di sini. Balas "lanjut" untuk menyelesaikan sisanya.',
    "pt": '\n\nO limite de execuções por rodada ({max_runs}) foi atingido, então vou parar por aqui. Responda "continuar" para eu concluir o restante.',
    "es": '\n\nSe alcanzó el límite de ejecuciones por ronda ({max_runs}), así que me detengo aquí. Responde "continuar" para terminar el resto.',
    "ja": "\n\nこのターンの連続実行上限（{max_runs}回）に達したため、ここで止めます。「続けて」と返信いただければ残りを進めます。",
    "ko": '\n\n한 턴 연속 실행 상한({max_runs}회)에 도달해 여기서 멈출게요. "계속"이라고 답장해 주시면 나머지를 마무리할게요.',
    "vi": '\n\nĐã đạt giới hạn số bước xử lý trong một lượt ({max_runs}) nên tôi tạm dừng tại đây. Hãy nhắn "tiếp tục" để tôi hoàn thành phần còn lại.',
}
_COLLAB_CAP_EMPTY_NO_LEFT: dict[str, str] = {
    "zh": "\n\n本轮已达到单轮连续运行上限（{max_runs} 次），先停在这里。",
    "zh-TW": "\n\n本輪已達到單輪連續執行上限（{max_runs} 次），先停在這裡。",
    "en": "\n\nReached the per-round run limit ({max_runs}), so I'm stopping here.",
    "id": "\n\nBatas eksekusi per putaran ({max_runs}) tercapai, jadi saya berhenti di sini.",
    "pt": "\n\nO limite de execuções por rodada ({max_runs}) foi atingido, então vou parar por aqui.",
    "es": "\n\nSe alcanzó el límite de ejecuciones por ronda ({max_runs}), así que me detengo aquí.",
    "ja": "\n\nこのターンの連続実行上限（{max_runs}回）に達したため、ここで止めます。",
    "ko": "\n\n한 턴 연속 실행 상한({max_runs}회)에 도달해 여기서 멈출게요.",
    "vi": "\n\nĐã đạt giới hạn số bước xử lý trong một lượt ({max_runs}) nên tôi tạm dừng tại đây.",
}


_EMPTY_FILE_ROLLBACK_SAVED_BY_LANG: dict[str, str] = {
    "zh": "\n\n本轮此前已保存{named}。",
    "zh-TW": "\n\n本輪此前已儲存{named}。",
    "en": "\n\nSaved earlier in this round: {named}.",
    "id": "\n\nSudah tersimpan sebelumnya di putaran ini: {named}.",
    "pt": "\n\nSalvo anteriormente nesta rodada: {named}.",
    "es": "\n\nGuardado anteriormente en esta ronda: {named}.",
    "ja": "\n\nこのターンで先に{named}を保存しました。",
    "ko": "\n\n이번 턴에서 앞서 {named} 내용을 저장했어요.",
    "vi": "\n\nĐã lưu trước đó trong lượt này: {named}.",
}


def empty_file_rollback_saved_summary(
    language_or_english: str | bool | None, titles: list[str]
) -> str | None:
    """空文件纠偏回滚收尾前，若本轮此前已有确认落库的文件且尚未向作者汇报正文，补一句简短的已保存摘要。"""
    lang = resolve_copy_language(language_or_english)
    named = format_localized_titles(lang, titles, max_items=10)
    if not named:
        return None
    template = _EMPTY_FILE_ROLLBACK_SAVED_BY_LANG.get(lang, _EMPTY_FILE_ROLLBACK_SAVED_BY_LANG["en"])
    return template.format(named=named)


def wrap_up_self_check_skipped_text(language_or_english: str | bool | None, titles: list[str]) -> str:
    """正文已落库、停在 </file> 上且待办仅剩常规自查时撞上收尾说明。"""
    lang = resolve_copy_language(language_or_english)
    named = format_localized_titles(lang, titles, max_items=10)
    if not named:
        return _WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK_BY_LANG.get(
            lang, WRAP_UP_SELF_CHECK_SKIPPED_FALLBACK_EN
        )
    return _WRAP_UP_SELF_CHECK_SKIPPED_BY_LANG.get(lang, WRAP_UP_SELF_CHECK_SKIPPED_TEXT_EN).format(
        named=named
    )


# 轮与轮之间收尾的暂停卡（与 runner 时限收尾同一张卡：limit=wall_clock，前端给「继续完成」按钮）。
# reason 进历史里的状态卡摘要，供下一轮的模型看；作者看到的卡片文案由前端 i18n 给出。
WRAP_UP_CARD_REASON = "这一轮的时间快用完了，没有再开始下一步。任务可能还没做完，回复「继续」就能接着做。"
WRAP_UP_CARD_REASON_EN = (
    "This round is almost out of time, so the next step was not started. "
    "The task may not be finished; reply \"continue\" to pick it up."
)


def _ai_messages_left_today(user_id: str) -> bool | None:
    """今天还能不能再发一条 AI 消息（每日条数，本轮已预扣）；读不到返回 None。"""
    from database import create_session
    from services.quota_service import quota_service

    try:
        with create_session() as session:
            allowed, _used, _limit = quota_service.check_ai_conversation_quota(session, user_id)
            return allowed
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Quota read for the wrap-up note failed: {type(exc).__name__}")
        return None


async def wrap_up_text(
    language_or_english: str | bool | None,
    *,
    request_context: AgentRequestContext | None = None,
) -> str:
    """收尾说明：确知今天的消息已用完时不叫作者回复「继续」；读不到额度时保持原说明。"""
    lang = resolve_copy_language(language_or_english)
    user_id = request_context.user_id if request_context is not None else None
    messages_left = await asyncio.to_thread(_ai_messages_left_today, user_id) if user_id else None
    if messages_left is False:
        return _WRAP_UP_NO_MESSAGES_BY_LANG.get(lang, WRAP_UP_TEXT_NO_MESSAGES_LEFT_EN)
    return _WRAP_UP_TEXT_BY_LANG.get(lang, WRAP_UP_TEXT_EN)


async def collaboration_cap_text(
    language_or_english: str | bool | None,
    max_runs: int,
    titles: list[str],
    *,
    request_context: AgentRequestContext | None = None,
) -> str:
    """多文件/多轮协作触及单轮连续运行上限（max_runs）时的确定性收尾说明，避免聊天正文为空。"""
    lang = resolve_copy_language(language_or_english)
    user_id = request_context.user_id if request_context is not None else None
    messages_left = await asyncio.to_thread(_ai_messages_left_today, user_id) if user_id else None
    named = format_localized_titles(lang, titles, max_items=10)
    if named:
        table = _COLLAB_CAP_NAMED_NO_LEFT if messages_left is False else _COLLAB_CAP_NAMED_CONTINUE
        return table.get(lang, table["en"]).format(named=named, max_runs=max_runs)
    table = _COLLAB_CAP_EMPTY_NO_LEFT if messages_left is False else _COLLAB_CAP_EMPTY_CONTINUE
    return table.get(lang, table["en"]).format(max_runs=max_runs)


# 续跑说明里附上的实际字数是程序事实（编辑器统计）；文案逐字沿用。
BODY_WORD_COUNT_HEADER = "[本轮正文字数]"
_BODY_WORD_COUNT_NOTE = (
    "以上是编辑器统计的实际字数；交接说明和对话里写的字数是写作时的估计，"
    "回复作者时只报这里的真实字数，不要为了凑近近似字数调用 edit_file 反复增删。"
)
BODY_WORD_COUNT_HEADER_EN = "[Saved body word counts]"
_BODY_WORD_COUNT_NOTE_EN = (
    "These are the real editor word counts; counts estimated while writing are only rough. "
    "Report only these real counts to the author, and never call edit_file to pad or trim toward an approximate word count."
)


def collect_body_word_counts(
    file_ids: list[str],
    *,
    request_context: AgentRequestContext | None = None,
) -> list[tuple[str, int]] | None:
    """本请求写过的正文类文件（draft / script）落库后的编辑器字数，按写入顺序。"""
    project_id = request_context.project_id if request_context is not None else None
    if not project_id or not file_ids or request_context is None:
        return None

    from sqlmodel import select

    from models import File

    with request_context.session_scope() as session:
        rows = session.exec(
            select(File.id, File.title, File.content).where(
                File.project_id == project_id,
                File.id.in_(file_ids),
                File.file_type.in_(CONTENT_FILE_TYPES),
                File.is_deleted.is_(False),
            )
        ).all()
    by_id = {row.id: (row.title or "", count_words(row.content or "")) for row in rows}
    return [by_id[file_id] for file_id in file_ids if file_id in by_id] or None


def read_body_tail(
    file_id: str,
    chars: int,
    *,
    request_context: AgentRequestContext | None = None,
) -> tuple[str, str] | None:
    """这个文件落库后的（标题，正文最后 chars 个字符）；文件不在当前作品里时返回 None。"""
    project_id = request_context.project_id if request_context is not None else None
    if not project_id or not file_id or request_context is None:
        return None

    from models import File

    with request_context.session_scope() as session:
        file = session.get(File, file_id)
        if file is None or file.project_id != project_id or file.is_deleted:
            return None
        content = (file.content or "").rstrip()
        return file.title or "", content[-chars:]


def format_body_word_counts(counts: list[tuple[str, int]] | None, *, english: bool = False) -> str:
    if not counts:
        return ""
    if english:
        lines = "\n".join(
            f'- "{title}": {words} words' if title else f"- {words} words" for title, words in counts
        )
        return f"\n\n{BODY_WORD_COUNT_HEADER_EN}\n{lines}\n{_BODY_WORD_COUNT_NOTE_EN}"
    lines = "\n".join(f"- 《{title}》{words} 字" if title else f"- {words} 字" for title, words in counts)
    return f"\n\n{BODY_WORD_COUNT_HEADER}\n{lines}\n{_BODY_WORD_COUNT_NOTE}"


CUT_BODY_WORD_COUNT_HEADER = "[截断处已保存的字数]"
_CUT_BODY_WORD_COUNT_NOTE = (
    "这是截断处落库正文的字数，续写之后会变；回复作者时这一章的字数报最后一次 edit_file 结果里的 new_word_count，"
    "不要报这里的数。"
)
CUT_BODY_WORD_COUNT_HEADER_EN = "[Saved word counts at cut]"
_CUT_BODY_WORD_COUNT_NOTE_EN = (
    "These are the word counts saved at the cut and will change after continuing; "
    "report new_word_count from the last edit_file result instead of the numbers here."
)


def format_cut_body_word_counts(counts: list[tuple[str, int]] | None, *, english: bool = False) -> str:
    """被输出上限截断、待续写的正文在截断处的字数：标明是截断时的数，最终字数以续写的 edit_file 结果为准。"""
    if not counts:
        return ""
    if english:
        lines = "\n".join(
            f'- "{title}": {words} words' if title else f"- {words} words" for title, words in counts
        )
        return f"\n\n{CUT_BODY_WORD_COUNT_HEADER_EN}\n{lines}\n{_CUT_BODY_WORD_COUNT_NOTE_EN}"
    lines = "\n".join(f"- 《{title}》{words} 字" if title else f"- {words} 字" for title, words in counts)
    return f"\n\n{CUT_BODY_WORD_COUNT_HEADER}\n{lines}\n{_CUT_BODY_WORD_COUNT_NOTE}"


def tool_result_failed(result: Any) -> bool:
    """TOOL_RESULT 事件的 result（MCP 文本载荷）是否是 status=error 的失败结果。"""
    payload = parse_mcp_tool_payload(result)
    return isinstance(payload, dict) and payload.get("status") == "error"


async def shape_agent_text(
    events: AsyncIterator[StreamEvent],
    shaper: AgentTextShaper,
) -> AsyncIterator[StreamEvent]:
    """一个 agent run 的事件流：TEXT 经 AgentTextShaper 整理后再交给循环（P3-16）。

    非文字事件（思考过程除外）结束当前这段文字：先把攒着的文字发出去（紧接着是工具调用
    且攒着的是英文过程句时丢掉），再发这个事件。
    """
    async for event in events:
        if event.type == StreamEventType.TEXT:
            text = shaper.feed(str(event.data.get("text") or ""))
            if text:
                yield StreamEvent(type=StreamEventType.TEXT, data={**event.data, "text": text})
            continue
        if event.type != StreamEventType.THINKING:
            rest = shaper.end_segment(before_tool_call=event.type == StreamEventType.TOOL_USE)
            if rest:
                yield StreamEvent(type=StreamEventType.TEXT, data={"text": rest})
        yield event
    rest = shaper.end_segment(before_tool_call=False)
    if rest:
        yield StreamEvent(type=StreamEventType.TEXT, data={"text": rest})
