"""单循环 agent 的文字在发给作者之前的整理（AgentTextShaper）。

作者写中文时，紧接工具调用的英文过程说明不发；作者写非中文时，紧接工具调用的短中文过程说明不发；
同一个 agent 隔着工具调用的两段文字之间补空行。
"""

from __future__ import annotations

import re

from core.i18n import canonical_language, is_zh_language

# 整章替换 / 截断补全的改写最终没有落库时给作者的固定说明（StreamAdapter 拒绝截断覆盖、
# loop 引擎放弃整章替换时共用一份）。
REWRITE_NOT_SAVED_NOTICE = "本次改写未保存，原文保持不变。"
REWRITE_NOT_SAVED_NOTICE_EN = "This rewrite was not saved. The original text is unchanged."

# 新正文写到单次回复的输出上限、在中途被截断（runner 的 output_capped）时给作者的固定说明：
# 截断处之前的正文已保存，不说这一章写完了。
BODY_CUT_AT_OUTPUT_CAP_NOTICE = "{titles}写到了单次回复的输出上限，正文已保存到中断处。"
BODY_CUT_AT_OUTPUT_CAP_NOTICE_EN = "{titles} reached the single-reply output limit; the text up to that point is saved."


def resolve_copy_language(language_or_english: str | bool | None) -> str:
    """Resolve a 9-locale canonical code from a language tag or legacy ``english: bool``."""
    if isinstance(language_or_english, bool):
        return "en" if language_or_english else "zh"
    resolved = canonical_language(language_or_english)
    if resolved is not None:
        return resolved
    return "zh" if is_zh_language(language_or_english) else "en"


_MORE_FILES_SUFFIX: dict[str, str] = {
    "zh": "等 {total} 份文件",
    "zh-TW": "等 {total} 份檔案",
    "en": " and {extra} more",
    "id": " dan {extra} lainnya",
    "pt": " e mais {extra}",
    "es": " y {extra} más",
    "ja": "ほか {extra} 件",
    "ko": " 외 {extra}건",
    "vi": " và {extra} tệp khác",
}


def format_localized_titles(
    language_or_english: str | bool | None,
    titles: list[str],
    *,
    max_items: int = 10,
) -> str:
    """Format a deduplicated list of saved file titles using locale-appropriate quotes and separators."""
    cleaned = list(dict.fromkeys(t.strip() for t in titles if isinstance(t, str) and t.strip()))
    if not cleaned:
        return ""
    lang = resolve_copy_language(language_or_english)
    shown = cleaned[:max_items]
    extra = len(cleaned) - len(shown)
    if lang in ("zh", "zh-TW"):
        named = "、".join(f"《{t}》" for t in shown)
    elif lang == "ja":
        named = "、".join(f"「{t}」" for t in shown)
    elif lang == "ko":
        named = ", ".join(f"‘{t}’" for t in shown)
    else:
        named = ", ".join(f'"{t}"' for t in shown)
    if extra > 0:
        named += _MORE_FILES_SUFFIX.get(lang, _MORE_FILES_SUFFIX["en"]).format(
            extra=extra, total=len(cleaned)
        )
    return named


_REWRITE_NOT_SAVED_BY_LANG: dict[str, str] = {
    "zh": REWRITE_NOT_SAVED_NOTICE,
    "zh-TW": "本次改寫未儲存，原文保持不變。",
    "en": REWRITE_NOT_SAVED_NOTICE_EN,
    "id": "Penulisan ulang ini tidak disimpan. Teks asli tidak berubah.",
    "pt": "Esta reescrita não foi salva. O texto original permanece inalterado.",
    "es": "Esta reescritura no se guardó. El texto original permanece sin cambios.",
    "ja": "この書き直しは保存されませんでした。元の本文は変更されていません。",
    "ko": "이번 다시 쓰기는 저장되지 않았어요. 원문은 그대로 유지돼요.",
    "vi": "Bản viết lại này chưa được lưu. Nội dung gốc vẫn giữ nguyên.",
}


def rewrite_not_saved_notice(language_or_english: str | bool | None) -> str:
    lang = resolve_copy_language(language_or_english)
    return _REWRITE_NOT_SAVED_BY_LANG.get(lang, REWRITE_NOT_SAVED_NOTICE_EN)


_SURPLUS_BODY_NOT_SAVED_BY_LANG: dict[str, str] = {
    "zh": "回复里多写出的一段正文没有写入文件，已保存的内容不受影响。",
    "zh-TW": "回覆裡多寫出的一段正文沒有寫入檔案，已儲存的內容不受影響。",
    "en": "Some extra body text in the reply was not written to the file. What was already saved is unaffected.",
    "id": "Sebagian teks tambahan dalam balasan tidak ditulis ke file. Isi yang sudah tersimpan tidak terpengaruh.",
    "pt": "Um trecho extra de texto na resposta não foi gravado no arquivo. O que já estava salvo não foi afetado.",
    "es": "Un fragmento adicional de texto en la respuesta no se escribió en el archivo. Lo que ya estaba guardado no se ve afectado.",
    "ja": "返信に余分に書かれた本文はファイルに書き込まれていません。保存済みの内容に影響はありません。",
    "ko": "답변에 추가로 작성된 본문은 파일에 기록되지 않았어요. 이미 저장된 내용에는 영향이 없어요.",
    "vi": "Một đoạn nội dung viết thừa trong câu trả lời không được ghi vào tệp. Phần đã lưu không bị ảnh hưởng.",
}


def surplus_body_not_saved_notice(language_or_english: str | bool | None) -> str:
    """The chapter was saved; only an extra block written after it (e.g. during the self-check) was dropped."""
    lang = resolve_copy_language(language_or_english)
    return _SURPLUS_BODY_NOT_SAVED_BY_LANG.get(lang, _SURPLUS_BODY_NOT_SAVED_BY_LANG["en"])


_CHAPTER_REWRITE_REFUSED_BY_LANG: dict[str, str] = {
    "zh": "这一章的整章替换没有保存，原文保持不变。这一轮先停在这里，确认这一章后再继续。",
    "zh-TW": "這一章的整章取代沒有儲存，原文保持不變。這一輪先停在這裡，確認這一章後再繼續。",
    "en": (
        "This chapter rewrite was not saved. The original text is unchanged. "
        "Stopping here; check the chapter and continue when ready."
    ),
    "id": (
        "Penggantian seluruh bab ini tidak disimpan. Teks asli tidak berubah. "
        "Berhenti di sini; periksa bab ini lalu lanjutkan jika sudah siap."
    ),
    "pt": (
        "A substituição completa deste capítulo não foi salva. O texto original permanece inalterado. "
        "Parando por aqui; revise o capítulo e continue quando estiver pronto."
    ),
    "es": (
        "El reemplazo completo de este capítulo no se guardó. El texto original permanece sin cambios. "
        "Me detengo aquí; revisa el capítulo y continúa cuando estés listo."
    ),
    "ja": (
        "この章の全文差し替えは保存されませんでした。元の本文は変更されていません。"
        "いったんここで止めますので、章の内容をご確認のうえ続けてください。"
    ),
    "ko": (
        "이 화의 전체 교체는 저장되지 않았어요. 원문은 그대로 유지돼요. "
        "여기서 멈출게요. 해당 화를 확인한 뒤 이어서 진행해 주세요."
    ),
    "vi": (
        "Bản thay thế toàn bộ chương này chưa được lưu. Nội dung gốc vẫn giữ nguyên. "
        "Tạm dừng tại đây; hãy kiểm tra lại chương này rồi tiếp tục khi sẵn sàng."
    ),
}


def chapter_rewrite_refused_notice(language_or_english: str | bool | None) -> str:
    lang = resolve_copy_language(language_or_english)
    return _CHAPTER_REWRITE_REFUSED_BY_LANG.get(lang, _CHAPTER_REWRITE_REFUSED_BY_LANG["en"])


_SELF_CHECK_SAVED_NAMED_MUTATED: dict[str, str] = {
    "zh": "{named}正文已保存。",
    "zh-TW": "{named}正文已儲存。",
    "en": "{named} saved.",
    "id": "{named} telah disimpan.",
    "pt": "Alterações salvas em {named}.",
    "es": "Cambios guardados en {named}.",
    "ja": "{named}の本文を保存しました。",
    "ko": "{named} 본문이 저장됐어요.",
    "vi": "Đã lưu {named}.",
}
_SELF_CHECK_SAVED_NAMED_CLEAN: dict[str, str] = {
    "zh": "{named}正文已保存，本次自查未对正文作修改。",
    "zh-TW": "{named}正文已儲存，本次自我檢查未對正文作修改。",
    "en": "{named} saved; no further changes were made during the self-check.",
    "id": "{named} telah disimpan; tidak ada perubahan tambahan saat pemeriksaan mandiri.",
    "pt": "Alterações salvas em {named}; nenhuma alteração adicional foi feita na revisão automática.",
    "es": "Cambios guardados en {named}; no se hicieron cambios adicionales durante la autorrevisión.",
    "ja": "{named}の本文を保存しました。自己チェックによる追加修正はありませんでした。",
    "ko": "{named} 본문이 저장됐어요. 자체 점검에서 추가 수정은 없었어요.",
    "vi": "Đã lưu {named}; không có chỉnh sửa bổ sung nào trong bước tự kiểm tra.",
}
_SELF_CHECK_SAVED_GENERIC_MUTATED: dict[str, str] = {
    "zh": "正文已保存。",
    "zh-TW": "正文已儲存。",
    "en": "Your draft has been saved.",
    "id": "Naskah Anda telah disimpan.",
    "pt": "O texto foi salvo.",
    "es": "El texto se guardó.",
    "ja": "本文を保存しました。",
    "ko": "작성한 본문이 저장됐어요.",
    "vi": "Nội dung đã được lưu.",
}
_SELF_CHECK_SAVED_GENERIC_CLEAN: dict[str, str] = {
    "zh": "正文已保存，本次自查未对正文作修改。",
    "zh-TW": "正文已儲存，本次自我檢查未對正文作修改。",
    "en": "Your draft has been saved; no further changes were made during the self-check.",
    "id": "Naskah Anda telah disimpan; tidak ada perubahan tambahan saat pemeriksaan mandiri.",
    "pt": "O texto foi salvo; nenhuma alteração adicional foi feita na revisão automática.",
    "es": "El texto se guardó; no se hicieron cambios adicionales durante la autorrevisión.",
    "ja": "本文を保存しました。自己チェックによる追加修正はありませんでした。",
    "ko": "작성한 본문이 저장됐어요. 자체 점검에서 추가 수정은 없었어요.",
    "vi": "Nội dung đã được lưu; không có chỉnh sửa bổ sung nào trong bước tự kiểm tra.",
}


def self_check_saved_fallback_text(
    language_or_english: str | bool | None,
    titles: list[str],
    *,
    mutated: bool = False,
) -> str:
    """Deterministic fallback reply when self_check emitted an unclaimed <file> block and no other chat text."""
    lang = resolve_copy_language(language_or_english)
    named = format_localized_titles(lang, titles, max_items=6)
    if named:
        table = _SELF_CHECK_SAVED_NAMED_MUTATED if mutated else _SELF_CHECK_SAVED_NAMED_CLEAN
        return table.get(lang, table["en"]).format(named=named)
    table = _SELF_CHECK_SAVED_GENERIC_MUTATED if mutated else _SELF_CHECK_SAVED_GENERIC_CLEAN
    return table.get(lang, table["en"])


_BODY_CUT_BY_LANG: dict[str, str] = {
    "zh": BODY_CUT_AT_OUTPUT_CAP_NOTICE,
    "zh-TW": "{titles}寫到了單次回覆的輸出上限，正文已儲存到中斷處。",
    "en": BODY_CUT_AT_OUTPUT_CAP_NOTICE_EN,
    "id": "{titles} mencapai batas panjang satu balasan; teks hingga titik itu telah disimpan.",
    "pt": "{titles} atingiu o limite de saída de uma única resposta; o texto até esse ponto foi salvo.",
    "es": "{titles} alcanzó el límite de salida de una sola respuesta; el texto hasta ese punto se guardó.",
    "ja": "{titles}は1回の返信の出力上限に達しました。中断箇所までの本文は保存されています。",
    "ko": "{titles} 작성 중 단일 응답 출력 한도에 도달했어요. 중단 지점까지의 본문은 저장됐어요.",
    "vi": "{titles} đã chạm giới hạn độ dài của một lượt trả lời; phần nội dung đến điểm dừng đã được lưu.",
}

_THIS_CHAPTER_FALLBACK: dict[str, str] = {
    "zh": "这一章",
    "zh-TW": "這一章",
    "en": "This chapter",
    "id": "Bab ini",
    "pt": "Este capítulo",
    "es": "Este capítulo",
    "ja": "この章",
    "ko": "이 화",
    "vi": "Chương này",
}


def this_chapter_fallback_label(language_or_english: str | bool | None) -> str:
    lang = resolve_copy_language(language_or_english)
    return _THIS_CHAPTER_FALLBACK.get(lang, _THIS_CHAPTER_FALLBACK["en"])


def body_cut_at_output_cap_notice(language_or_english: str | bool | None, titles: str) -> str:
    lang = resolve_copy_language(language_or_english)
    return _BODY_CUT_BY_LANG.get(lang, BODY_CUT_AT_OUTPUT_CAP_NOTICE_EN).format(titles=titles)


_SAVED_FILES_EMPTY_REPLY_NAMED: dict[str, str] = {
    "zh": "已完成并保存{named}。",
    "zh-TW": "已完成並儲存{named}。",
    "en": "Saved {named}.",
    "id": "{named} telah disimpan.",
    "pt": "Alterações salvas em {named}.",
    "es": "Cambios guardados en {named}.",
    "ja": "{named}を保存しました。",
    "ko": "{named} 내용을 저장했어요.",
    "vi": "Đã lưu {named}.",
}
_SAVED_FILES_EMPTY_REPLY_GENERIC: dict[str, str] = {
    "zh": "本轮文件改动已保存。",
    "zh-TW": "本輪檔案改動已儲存。",
    "en": "Your changes have been saved.",
    "id": "Perubahan file telah disimpan.",
    "pt": "As alterações foram salvas.",
    "es": "Los cambios se guardaron.",
    "ja": "ファイルへの変更を保存しました。",
    "ko": "파일 변경 사항을 저장했어요.",
    "vi": "Các thay đổi đã được lưu.",
}


def saved_files_empty_reply_fallback_text(
    language_or_english: str | bool | None,
    titles: list[str],
) -> str:
    """Deterministic chat fallback when a turn saved files/edits cleanly but emitted no visible prose."""
    lang = resolve_copy_language(language_or_english)
    named = format_localized_titles(lang, titles, max_items=6)
    if named:
        return _SAVED_FILES_EMPTY_REPLY_NAMED.get(lang, _SAVED_FILES_EMPTY_REPLY_NAMED["en"]).format(
            named=named
        )
    return _SAVED_FILES_EMPTY_REPLY_GENERIC.get(lang, _SAVED_FILES_EMPTY_REPLY_GENERIC["en"])


_EMPTY_REPLY_BY_LANG: dict[str, str] = {
    "zh": "这次没有生成回复。",
    "zh-TW": "這次沒有產生回覆。",
    "en": "No reply was generated this time.",
    "id": "Kali ini tidak ada balasan yang dihasilkan.",
    "pt": "Nenhuma resposta foi gerada desta vez.",
    "es": "Esta vez no se generó ninguna respuesta.",
    "ja": "今回は返信が生成されませんでした。",
    "ko": "이번에는 답변이 생성되지 않았어요.",
    "vi": "Lần này không có câu trả lời nào được tạo.",
}
_EMPTY_REPLY_RESEND_BY_LANG: dict[str, str] = {
    "zh": "这次没有生成回复，可以把刚才的要求再发一次。",
    "zh-TW": "這次沒有產生回覆，可以把剛才的要求再傳送一次。",
    "en": "No reply was generated this time. You can send the request again.",
    "id": "Kali ini tidak ada balasan yang dihasilkan. Anda bisa mengirim permintaan tadi sekali lagi.",
    "pt": "Nenhuma resposta foi gerada desta vez. Você pode enviar o pedido novamente.",
    "es": "Esta vez no se generó ninguna respuesta. Puedes enviar la petición de nuevo.",
    "ja": "今回は返信が生成されませんでした。先ほどの依頼をもう一度送信してください。",
    "ko": "이번에는 답변이 생성되지 않았어요. 방금 요청을 다시 보내 주세요.",
    "vi": "Lần này không có câu trả lời nào được tạo. Bạn có thể gửi lại yêu cầu vừa rồi.",
}


def empty_reply_notice(language_or_english: str | bool | None, *, can_resend: bool) -> str:
    """A round that ended normally without any visible reply. States only that; claims nothing about files.

    ``can_resend`` is False when an action already succeeded: sending the same request again could repeat it.
    """
    lang = resolve_copy_language(language_or_english)
    table = _EMPTY_REPLY_RESEND_BY_LANG if can_resend else _EMPTY_REPLY_BY_LANG
    return table.get(lang, table["en"])


_COMPACTION_STATUS: dict[str, dict[str, str]] = {
    "compacting": {
        "zh": "正在压缩对话…",
        "zh-TW": "正在壓縮對話…",
        "en": "Compacting conversation…",
        "id": "Meringkas percakapan…",
        "pt": "Compactando a conversa…",
        "es": "Compactando la conversación…",
        "ja": "会話を圧縮しています…",
        "ko": "대화를 압축하는 중…",
        "vi": "Đang cô đọng cuộc trò chuyện…",
    },
    "archived": {
        "zh": "已归档较早的只读上下文以释放空间，继续生成…",
        "zh-TW": "已封存較早的參考內容以釋放空間，繼續生成…",
        "en": "Archived earlier read results to free context; continuing…",
        "id": "Hasil bacaan lama telah diarsipkan untuk mengosongkan konteks; melanjutkan…",
        "pt": "Resultados de leitura anteriores arquivados para liberar contexto; continuando…",
        "es": "Se archivaron lecturas anteriores para liberar contexto; continuando…",
        "ja": "コンテキスト確保のため過去の閲覧結果をアーカイブしました。生成を続けます…",
        "ko": "컨텍스트 확보를 위해 이전 읽기 결과를 보관했어요. 계속 생성할게요…",
        "vi": "Đã lưu trữ kết quả đọc cũ để giải phóng ngữ cảnh; đang tiếp tục…",
    },
    "skipped": {
        "zh": "未能压缩对话，按原样继续",
        "zh-TW": "未能壓縮對話，按原樣繼續",
        "en": "Couldn't compact the conversation; continuing as is",
        "id": "Tidak dapat meringkas percakapan; melanjutkan apa adanya",
        "pt": "Não foi possível compactar a conversa; continuando como está",
        "es": "No se pudo compactar la conversación; continuando tal cual",
        "ja": "会話を圧縮できませんでした。そのまま続行します",
        "ko": "대화를 압축하지 못했어요. 그대로 이어서 진행할게요",
        "vi": "Không thể cô đọng cuộc trò chuyện; tiếp tục như hiện tại",
    },
}


def compaction_status_text(language_or_english: str | bool | None, kind: str) -> str:
    lang = resolve_copy_language(language_or_english)
    table = _COMPACTION_STATUS.get(kind, _COMPACTION_STATUS["compacting"])
    return table.get(lang, table["en"])


_UNTITLED_BY_LANG: dict[str, str] = {
    "zh": "未命名",
    "zh-TW": "未命名",
    "en": "Untitled",
    "id": "Tanpa Judul",
    "pt": "Sem título",
    "es": "Sin título",
    "ja": "無題",
    "ko": "제목 없음",
    "vi": "Chưa đặt tên",
}


def untitled_label(language_or_english: str | bool | None) -> str:
    lang = resolve_copy_language(language_or_english)
    return _UNTITLED_BY_LANG.get(lang, _UNTITLED_BY_LANG["en"])


_MEMORY_OVERFLOW_PRIOR_CHAT: dict[str, str] = {
    "zh": "\n\n（项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。）",
    "zh-TW": "\n\n（AI 記憶欄位超出字數上限，本次暫未更新 AI 記憶，原有內容保持不變。）",
    "en": "\n\n(AI Memory exceeded the length limit and was not updated this round; existing AI Memory remains unchanged.)",
    "id": "\n\n(Memori AI melebihi batas panjang dan tidak diperbarui pada putaran ini; Memori AI yang ada tetap tidak berubah.)",
    "pt": "\n\n(A Memória da IA excedeu o limite de tamanho e não foi atualizada nesta rodada; a memória existente permanece inalterada.)",
    "es": "\n\n(La Memoria de la IA superó el límite de longitud y no se actualizó en esta ronda; la memoria existente permanece sin cambios.)",
    "ja": "\n\n（AIメモリの項目が文字数上限を超えたため、このターンでは更新しませんでした。既存のAIメモリは変更されていません。）",
    "ko": "\n\n(AI 메모리 항목이 길이 제한을 초과해서 이번 턴에는 업데이트하지 않았어요. 기존 AI 메모리는 그대로 유지돼요.)",
    "vi": "\n\n(Bộ nhớ AI vượt quá giới hạn độ dài nên chưa được cập nhật trong lượt này; Bộ nhớ AI hiện có vẫn giữ nguyên.)",
}
_MEMORY_OVERFLOW_SAVED_NAMED: dict[str, str] = {
    "zh": "{named}已保存；项目记忆字段超出字数上限，本次暂未更新项目记忆，其余已完成内容不受影响。",
    "zh-TW": "{named}已儲存；AI 記憶欄位超出字數上限，本次暫未更新 AI 記憶，其餘已完成內容不受影響。",
    "en": "Saved {named}. AI Memory exceeded the length limit and was not updated this round, while all saved files remain intact.",
    "id": "{named} telah disimpan. Memori AI melebihi batas panjang dan tidak diperbarui pada putaran ini, sementara semua file yang tersimpan tetap aman.",
    "pt": "Alterações salvas em {named}. A Memória da IA excedeu o limite de tamanho e não foi atualizada nesta rodada; todos os arquivos salvos permanecem intactos.",
    "es": "Cambios guardados en {named}. La Memoria de la IA superó el límite de longitud y no se actualizó en esta ronda; todos los archivos guardados permanecen intactos.",
    "ja": "{named}を保存しました。AIメモリの項目が上限を超えたためこのターンでは更新しませんでしたが、保存済みのファイルはそのまま保たれています。",
    "ko": "{named} 내용을 저장했어요. AI 메모리 항목이 길이 제한을 초과해 이번 턴에는 업데이트하지 않았고, 저장된 파일은 모두 안전하게 유지돼요.",
    "vi": "Đã lưu {named}. Bộ nhớ AI vượt quá giới hạn độ dài nên chưa được cập nhật trong lượt này; toàn bộ tệp đã lưu vẫn nguyên vẹn.",
}
_MEMORY_OVERFLOW_WRITE_OK: dict[str, str] = {
    "zh": "本轮已完成的文件改动已保存；项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。",
    "zh-TW": "本輪已完成的檔案改動已儲存；AI 記憶欄位超出字數上限，本次暫未更新 AI 記憶，原有內容保持不變。",
    "en": "Your file changes have been saved. AI Memory exceeded the length limit and was not updated this round; existing AI Memory remains unchanged.",
    "id": "Perubahan file Anda telah disimpan. Memori AI melebihi batas panjang dan tidak diperbarui pada putaran ini; Memori AI yang ada tetap tidak berubah.",
    "pt": "As alterações nos arquivos foram salvas. A Memória da IA excedeu o limite de tamanho e não foi atualizada nesta rodada; a memória existente permanece inalterada.",
    "es": "Se guardaron los cambios en los archivos. La Memoria de la IA superó el límite de longitud y no se actualizó en esta ronda; la memoria existente permanece sin cambios.",
    "ja": "ファイルへの変更を保存しました。AIメモリの項目が上限を超えたためこのターンでは更新しませんでした。既存のAIメモリは変更されていません。",
    "ko": "파일 변경 사항을 저장했어요. AI 메모리 항목이 길이 제한을 초과해 이번 턴에는 업데이트하지 않았고, 기존 AI 메모리는 그대로 유지돼요.",
    "vi": "Các thay đổi tệp đã được lưu. Bộ nhớ AI vượt quá giới hạn độ dài nên chưa được cập nhật trong lượt này; Bộ nhớ AI hiện có vẫn giữ nguyên.",
}
_MEMORY_OVERFLOW_NO_WRITE: dict[str, str] = {
    "zh": "项目记忆字段超出字数上限，本次暂未更新项目记忆，原有内容保持不变。您可以在项目记忆面板中适当精简后再试。",
    "zh-TW": "AI 記憶欄位超出字數上限，本次暫未更新 AI 記憶，原有內容保持不變。你可以在「AI 記憶」面板中適當精簡後再試。",
    "en": "AI Memory exceeded the length limit and was not updated this round; existing AI Memory remains unchanged. You can trim it in the AI Memory panel and try again.",
    "id": "Memori AI melebihi batas panjang dan tidak diperbarui pada putaran ini; Memori AI yang ada tetap tidak berubah. Anda dapat meringkasnya di panel Memori AI lalu mencoba lagi.",
    "pt": "A Memória da IA excedeu o limite de tamanho e não foi atualizada nesta rodada; a memória existente permanece inalterada. Você pode resumi-la no painel Memória da IA e tentar novamente.",
    "es": "La Memoria de la IA superó el límite de longitud y no se actualizó en esta ronda; la memoria existente permanece sin cambios. Puedes acortarla en el panel Memoria de la IA e intentarlo de nuevo.",
    "ja": "AIメモリの項目が文字数上限を超えたため、このターンでは更新しませんでした。既存のAIメモリは変更されていません。AIメモリパネルで内容を整理してから再度お試しください。",
    "ko": "AI 메모리 항목이 길이 제한을 초과해서 이번 턴에는 업데이트하지 않았어요. 기존 AI 메모리는 그대로 유지돼요. AI 메모리 패널에서 내용을 정리한 뒤 다시 시도해 주세요.",
    "vi": "Bộ nhớ AI vượt quá giới hạn độ dài nên chưa được cập nhật trong lượt này; Bộ nhớ AI hiện có vẫn giữ nguyên. Bạn có thể rút gọn trong bảng Bộ nhớ AI rồi thử lại.",
}


def memory_overflow_wrap_up_text(
    language_or_english: str | bool | None,
    saved_titles: list[str],
    *,
    has_prior_chat_text: bool,
    write_succeeded: bool = False,
) -> str:
    """Deterministic 9-locale wrap-up when ``update_project`` overflow soft-stops a stubborn run."""
    lang = resolve_copy_language(language_or_english)
    if has_prior_chat_text:
        return _MEMORY_OVERFLOW_PRIOR_CHAT.get(lang, _MEMORY_OVERFLOW_PRIOR_CHAT["en"])
    named = format_localized_titles(lang, saved_titles, max_items=10)
    if named:
        return _MEMORY_OVERFLOW_SAVED_NAMED.get(lang, _MEMORY_OVERFLOW_SAVED_NAMED["en"]).format(
            named=named
        )
    if write_succeeded:
        return _MEMORY_OVERFLOW_WRITE_OK.get(lang, _MEMORY_OVERFLOW_WRITE_OK["en"])
    return _MEMORY_OVERFLOW_NO_WRITE.get(lang, _MEMORY_OVERFLOW_NO_WRITE["en"])


_STREAM_STATUS_LABELS: dict[str, dict[str, str]] = {
    "assembling_context": {
        "zh": "正在组装上下文...",
        "zh-TW": "正在整理參考內容…",
        "en": "Assembling context…",
        "id": "Menyiapkan konteks…",
        "pt": "Montando o contexto…",
        "es": "Preparando el contexto…",
        "ja": "コンテキストを準備しています…",
        "ko": "컨텍스트를 준비하는 중…",
        "vi": "Đang chuẩn bị ngữ cảnh…",
    },
    "thinking": {
        "zh": "正在思考...",
        "zh-TW": "正在思考…",
        "en": "Thinking…",
        "id": "Sedang berpikir…",
        "pt": "Pensando…",
        "es": "Pensando…",
        "ja": "思考中…",
        "ko": "생각하는 중…",
        "vi": "Đang suy nghĩ…",
    },
}


def stream_status_text(language_or_english: str | bool | None, kind: str) -> str:
    """Localized transient thinking-pill label for stream preparation stages."""
    lang = resolve_copy_language(language_or_english)
    table = _STREAM_STATUS_LABELS.get(kind, _STREAM_STATUS_LABELS["thinking"])
    return table.get(lang, table["en"])


_PERSISTED_THINKING_TRUNCATION_MARKERS: dict[str, str] = {
    "zh": "\n…（思考过程过长，已截断保存）",
    "zh-TW": "\n…（思考過程過長，已截斷儲存）",
    "en": "\n… (thinking truncated for storage)",
    "id": "\n… (proses berpikir dipersingkat untuk penyimpanan)",
    "pt": "\n… (raciocínio truncado para armazenamento)",
    "es": "\n… (razonamiento truncado para almacenamiento)",
    "ja": "\n…（思考が長いため一部を省略して保存しました）",
    "ko": "\n… (저장을 위해 추론 과정 일부가 생략되었어요)",
    "vi": "\n… (quá trình suy nghĩ đã được rút gọn để lưu trữ)",
}


def persisted_thinking_truncation_marker(language_or_english: str | bool | None) -> str:
    """Localized truncation marker appended when persisted thinking blocks exceed the storage cap."""
    lang = resolve_copy_language(language_or_english)
    return _PERSISTED_THINKING_TRUNCATION_MARKERS.get(lang, _PERSISTED_THINKING_TRUNCATION_MARKERS["en"])


_TOOL_PREPARING_LABELS_9: dict[str, dict[str, str]] = {
    "edit_file": {
        "zh": "正在准备编辑文件…",
        "zh-TW": "正在準備編輯檔案…",
        "en": "Preparing file edits…",
        "id": "Menyiapkan editan file…",
        "pt": "Preparando edições no arquivo…",
        "es": "Preparando ediciones del archivo…",
        "ja": "ファイルの編集を準備中…",
        "ko": "파일 편집을 준비하는 중…",
        "vi": "Đang chuẩn bị chỉnh sửa tệp…",
    },
    "batch_replace_files": {
        "zh": "正在准备批量替换…",
        "zh-TW": "正在準備批次取代…",
        "en": "Preparing batch replace…",
        "id": "Menyiapkan penggantian massal…",
        "pt": "Preparando substituição em lote…",
        "es": "Preparando reemplazo por lotes…",
        "ja": "一括置換を準備中…",
        "ko": "일괄 바꾸기를 준비하는 중…",
        "vi": "Đang chuẩn bị thay thế hàng loạt…",
    },
    "write_chapter": {
        "zh": "正在准备写入章节…",
        "zh-TW": "正在準備寫入章節…",
        "en": "Preparing to write chapter…",
        "id": "Menyiapkan penulisan bab…",
        "pt": "Preparando a escrita do capítulo…",
        "es": "Preparando la escritura del capítulo…",
        "ja": "章の執筆を準備中…",
        "ko": "회차 작성을 준비하는 중…",
        "vi": "Đang chuẩn bị viết chương…",
    },
    "create_file": {
        "zh": "正在准备创建文件…",
        "zh-TW": "正在準備建立檔案…",
        "en": "Preparing new file…",
        "id": "Menyiapkan file baru…",
        "pt": "Preparando novo arquivo…",
        "es": "Preparando nuevo archivo…",
        "ja": "新しいファイルを準備中…",
        "ko": "새 파일을 준비하는 중…",
        "vi": "Đang chuẩn bị tạo tệp mới…",
    },
    "read_files": {
        "zh": "正在准备读取文件…",
        "zh-TW": "正在準備讀取檔案…",
        "en": "Reading files…",
        "id": "Membaca file…",
        "pt": "Preparando leitura de arquivos…",
        "es": "Preparando lectura de archivos…",
        "ja": "ファイルの読み込みを準備中…",
        "ko": "파일 읽기를 준비하는 중…",
        "vi": "Đang chuẩn bị đọc tệp…",
    },
    "search_files": {
        "zh": "正在准备检索文件…",
        "zh-TW": "正在準備檢索檔案…",
        "en": "Preparing file search…",
        "id": "Menyiapkan pencarian file…",
        "pt": "Preparando busca nos arquivos…",
        "es": "Preparando búsqueda en archivos…",
        "ja": "ファイルの検索を準備中…",
        "ko": "파일 검색을 준비하는 중…",
        "vi": "Đang chuẩn bị tìm kiếm tệp…",
    },
    "query_files": {
        "zh": "正在准备检索文件…",
        "zh-TW": "正在準備檢索檔案…",
        "en": "Preparing file lookup…",
        "id": "Menyiapkan pencarian file…",
        "pt": "Preparando consulta de arquivos…",
        "es": "Preparando consulta de archivos…",
        "ja": "ファイルの照会を準備中…",
        "ko": "파일 조회를 준비하는 중…",
        "vi": "Đang chuẩn bị tra cứu tệp…",
    },
    "update_project": {
        "zh": "正在准备更新项目…",
        "zh-TW": "正在準備更新專案…",
        "en": "Preparing project update…",
        "id": "Menyiapkan pembaruan proyek…",
        "pt": "Preparando atualização do projeto…",
        "es": "Preparando actualización del proyecto…",
        "ja": "プロジェクトの更新を準備中…",
        "ko": "프로젝트 업데이트를 준비하는 중…",
        "vi": "Đang chuẩn bị cập nhật dự án…",
    },
    "delete_file": {
        "zh": "正在准备删除文件…",
        "zh-TW": "正在準備刪除檔案…",
        "en": "Preparing file deletion…",
        "id": "Menyiapkan penghapusan file…",
        "pt": "Preparando exclusão de arquivo…",
        "es": "Preparando eliminación del archivo…",
        "ja": "ファイルの削除を準備中…",
        "ko": "파일 삭제를 준비하는 중…",
        "vi": "Đang chuẩn bị xóa tệp…",
    },
    "rename_file": {
        "zh": "正在准备重命名文件…",
        "zh-TW": "正在準備重新命名檔案…",
        "en": "Preparing file rename…",
        "id": "Menyiapkan penggantian nama file…",
        "pt": "Preparando renomeação de arquivo…",
        "es": "Preparando cambio de nombre…",
        "ja": "ファイル名の変更を準備中…",
        "ko": "파일 이름 변경을 준비하는 중…",
        "vi": "Đang chuẩn bị đổi tên tệp…",
    },
    "load_skill": {
        "zh": "正在加载写作技能…",
        "zh-TW": "正在載入寫作技能…",
        "en": "Loading writing skill…",
        "id": "Memuat skill menulis…",
        "pt": "Carregando habilidade de escrita…",
        "es": "Cargando habilidad de escritura…",
        "ja": "執筆スキルを読み込み中…",
        "ko": "글쓰기 스킬을 불러오는 중…",
        "vi": "Đang tải kỹ năng viết…",
    },
    "read_skill_resource": {
        "zh": "正在读取技能参考资料…",
        "zh-TW": "正在讀取技能參考資料…",
        "en": "Reading skill reference…",
        "id": "Membaca referensi skill…",
        "pt": "Lendo referência da habilidade…",
        "es": "Leyendo referencia de la habilidad…",
        "ja": "スキルの参考資料を読み込み中…",
        "ko": "스킬 참고 자료를 읽는 중…",
        "vi": "Đang đọc tài liệu tham khảo của kỹ năng…",
    },
}
_TOOL_PREPARING_DEFAULT: dict[str, str] = {
    "zh": "正在准备调用工具…",
    "zh-TW": "正在準備呼叫工具…",
    "en": "Preparing tool call…",
    "id": "Menyiapkan pemanggilan alat…",
    "pt": "Preparando chamada de ferramenta…",
    "es": "Preparando llamada de herramienta…",
    "ja": "ツールの呼び出しを準備中…",
    "ko": "도구 호출을 준비하는 중…",
    "vi": "Đang chuẩn bị gọi công cụ…",
}

_TOOL_ARG_PROGRESS_LABELS_9: dict[str, dict[str, str]] = {
    "edit_file": {
        "zh": "正在生成文件修改内容（约 {chars} 字符）…",
        "zh-TW": "正在產生檔案修改內容（約 {chars} 字元）…",
        "en": "Generating file edits (~{chars} chars)…",
        "id": "Membuat editan file (~{chars} karakter)…",
        "pt": "Gerando edições no arquivo (~{chars} caracteres)…",
        "es": "Generando ediciones del archivo (~{chars} caracteres)…",
        "ja": "ファイルの編集内容を作成中（約 {chars} 文字）…",
        "ko": "파일 수정 내용을 생성하는 중(약 {chars}자)…",
        "vi": "Đang tạo nội dung chỉnh sửa tệp (~{chars} ký tự)…",
    },
    "batch_replace_files": {
        "zh": "正在准备批量替换参数（约 {chars} 字符）…",
        "zh-TW": "正在準備批次取代參數（約 {chars} 字元）…",
        "en": "Preparing batch replace (~{chars} chars)…",
        "id": "Menyiapkan penggantian massal (~{chars} karakter)…",
        "pt": "Preparando substituição em lote (~{chars} caracteres)…",
        "es": "Preparando reemplazo por lotes (~{chars} caracteres)…",
        "ja": "一括置換の内容を準備中（約 {chars} 文字）…",
        "ko": "일괄 바꾸기를 준비하는 중(약 {chars}자)…",
        "vi": "Đang chuẩn bị thay thế hàng loạt (~{chars} ký tự)…",
    },
    "write_chapter": {
        "zh": "正在准备写入章节（约 {chars} 字符）…",
        "zh-TW": "正在準備寫入章節（約 {chars} 字元）…",
        "en": "Preparing to write chapter (~{chars} chars)…",
        "id": "Menyiapkan penulisan bab (~{chars} karakter)…",
        "pt": "Preparando escrita do capítulo (~{chars} caracteres)…",
        "es": "Preparando escritura del capítulo (~{chars} caracteres)…",
        "ja": "章の執筆を準備中（約 {chars} 文字）…",
        "ko": "회차 작성을 준비하는 중(약 {chars}자)…",
        "vi": "Đang chuẩn bị viết chương (~{chars} ký tự)…",
    },
    "create_file": {
        "zh": "正在准备创建文件（约 {chars} 字符）…",
        "zh-TW": "正在準備建立檔案（約 {chars} 字元）…",
        "en": "Preparing new file (~{chars} chars)…",
        "id": "Menyiapkan file baru (~{chars} karakter)…",
        "pt": "Preparando novo arquivo (~{chars} caracteres)…",
        "es": "Preparando nuevo archivo (~{chars} caracteres)…",
        "ja": "新しいファイルを準備中（約 {chars} 文字）…",
        "ko": "새 파일을 준비하는 중(약 {chars}자)…",
        "vi": "Đang chuẩn bị tạo tệp mới (~{chars} ký tự)…",
    },
    "update_project": {
        "zh": "正在准备更新项目（约 {chars} 字符）…",
        "zh-TW": "正在準備更新專案（約 {chars} 字元）…",
        "en": "Preparing project update (~{chars} chars)…",
        "id": "Menyiapkan pembaruan proyek (~{chars} karakter)…",
        "pt": "Preparando atualização do projeto (~{chars} caracteres)…",
        "es": "Preparando actualización del proyecto (~{chars} caracteres)…",
        "ja": "プロジェクトの更新を準備中（約 {chars} 文字）…",
        "ko": "프로젝트 업데이트를 준비하는 중(약 {chars}자)…",
        "vi": "Đang chuẩn bị cập nhật dự án (~{chars} ký tự)…",
    },
}
_TOOL_ARG_PROGRESS_DEFAULT: dict[str, str] = {
    "zh": "正在准备工具参数（约 {chars} 字符）…",
    "zh-TW": "正在準備工具參數（約 {chars} 字元）…",
    "en": "Preparing action (~{chars} chars)…",
    "id": "Menyiapkan tindakan (~{chars} karakter)…",
    "pt": "Preparando parâmetros da ferramenta (~{chars} caracteres)…",
    "es": "Preparando parámetros de la herramienta (~{chars} caracteres)…",
    "ja": "ツール引数を準備中（約 {chars} 文字）…",
    "ko": "작업을 준비하는 중(약 {chars}자)…",
    "vi": "Đang chuẩn bị thao tác (~{chars} ký tự)…",
}


def tool_preparing_text(language_or_english: str | bool | None, tool_name: str) -> str:
    """Localized transient pill shown while a tool call is starting."""
    lang = resolve_copy_language(language_or_english)
    table = _TOOL_PREPARING_LABELS_9.get(tool_name, _TOOL_PREPARING_DEFAULT)
    return table.get(lang, table["en"])


def tool_arg_progress_text(language_or_english: str | bool | None, tool_name: str, chars: int) -> str:
    """Localized transient pill shown while streaming large tool-call arguments."""
    lang = resolve_copy_language(language_or_english)
    table = _TOOL_ARG_PROGRESS_LABELS_9.get(tool_name, _TOOL_ARG_PROGRESS_DEFAULT)
    return table.get(lang, table["en"]).format(chars=chars)


_DEADLINE_PAUSE_REASON_BY_LANG: dict[str, str] = {
    "zh": "这一轮的时间用完了，已经写进文件的内容都保存了。任务可能还没做完，回复「继续」就能接着做。",
    "zh-TW": "這一輪的時間用完了，已經寫進檔案的內容都已儲存。任務可能還沒完成，回覆「繼續」就能接著做。",
    "en": (
        "This round ran out of time; everything already written to files is saved. "
        "The task may not be finished; reply \"continue\" to pick it up."
    ),
    "id": (
        "Waktu putaran ini habis; semua yang sudah ditulis ke file telah disimpan. "
        "Tugas mungkin belum selesai—balas \"lanjut\" untuk meneruskan."
    ),
    "pt": (
        "O tempo desta rodada acabou; tudo o que já foi escrito nos arquivos foi salvo. "
        "A tarefa pode não ter terminado; responda \"continuar\" para retomar."
    ),
    "es": (
        "Se acabó el tiempo de esta ronda; todo lo ya escrito en los archivos se guardó. "
        "Puede que la tarea no haya terminado; responde \"continuar\" para retomarla."
    ),
    "ja": (
        "このターンの制限時間に達しました。ファイルに書き込んだ内容は保存されています。"
        "作業がまだ残っている場合は、「続けて」と返信すると再開できます。"
    ),
    "ko": (
        "이번 턴의 제한 시간이 끝났어요. 파일에 작성한 내용은 모두 저장됐어요. "
        "아직 작업이 남았다면 \"계속\"이라고 답장해 이어서 진행해 주세요."
    ),
    "vi": (
        "Lượt này đã hết thời gian; toàn bộ nội dung đã ghi vào tệp đều đã được lưu. "
        "Có thể công việc chưa xong—hãy trả lời \"tiếp tục\" để làm tiếp."
    ),
}


def deadline_pause_reason(language_or_english: str | bool | None) -> str:
    """Localized pause-card reason when a wall-clock deadline pauses a turn with saved files."""
    lang = resolve_copy_language(language_or_english)
    return _DEADLINE_PAUSE_REASON_BY_LANG.get(lang, _DEADLINE_PAUSE_REASON_BY_LANG["en"])


_CJK = r"㐀-鿿豈-﫿"


# ------------------------------------------------------------------ 流式正文

# 作者写中文时，调用工具前那句以英文为主的过程说明（「Now create the 分集大纲 file.」）
# 不发给作者。只看「紧接着就调用工具」的那一小段：最后的总结、写进文件的正文都不过滤。
_CJK_CHAR_RE = re.compile(rf"[{_CJK}]")
_KANA_CHAR_RE = re.compile(r"[\u3040-\u30ff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
# 这么长还没定下来就照常发出去（不再等），过程说明通常就一句话。
NARRATION_BUFFER_MAX_CHARS = 120
# 汉字已经占多数、且有这么多个时，这段肯定不是英文过程句，立刻发出去。
_CJK_FLUSH_MIN_CHARS = 4
# 非汉字字母已经占多数、且有这么多个时，这段肯定不是中文过程句，立刻发出去。
_NON_CJK_ALPHA_FLUSH_MIN_CHARS = 4


def _count_non_cjk_alpha(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha() and not _CJK_CHAR_RE.match(ch))


def is_english_process_narration(text: str) -> bool:
    """一小段以英文为主的说明：以英文开头，英文字母至少是汉字的两倍。"""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > NARRATION_BUFFER_MAX_CHARS:
        return False
    if not _ASCII_LETTER_RE.match(stripped):
        return False
    letters = len(_ASCII_LETTER_RE.findall(stripped))
    cjk = len(_CJK_CHAR_RE.findall(stripped))
    return letters >= 4 and letters >= 2 * cjk


def is_cjk_process_narration(text: str) -> bool:
    """一小段以中文汉字为主的过程旁白：≤120 字、不含 `<` 与日语假名、以汉字开头且汉字数不少于非汉字字母数。

    纯展示层有界语法判定（镜像 ``is_english_process_narration``），仅在非中文会话、作者消息不含汉字且
    紧接工具调用前生效，绝不触碰正文、`<file>` 块、日语文本或最终总结回复。
    """
    stripped = (text or "").strip()
    if not stripped or len(stripped) > NARRATION_BUFFER_MAX_CHARS or "<" in stripped:
        return False
    if _KANA_CHAR_RE.search(stripped):
        return False
    if not _CJK_CHAR_RE.match(stripped):
        return False
    cjk = len(_CJK_CHAR_RE.findall(stripped))
    non_cjk_alpha = _count_non_cjk_alpha(stripped)
    return cjk >= 2 and cjk >= non_cjk_alpha


def text_contains_cjk(text: object) -> bool:
    return isinstance(text, str) and bool(_CJK_CHAR_RE.search(text))


_FILE_TAG_PREFIXES: tuple[str, ...] = ("<file", "]<\x5dminimax")


def _is_file_tag_chunk(text: str) -> bool:
    """片段是否以 ``<file>``（或其流式首片段如 ``<`` / ``<fi`` / MiniMax 分隔符）开头。

    用于避免在续跑首段或工具后紧接的 ``<file>`` 正文前补空行；同时不对普通以 ``<`` 开头的
    剧本/正文（如 ``<第一幕>``）误跳分隔。
    """
    stripped = text.lstrip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in _FILE_TAG_PREFIXES):
        return True
    # 流式拆包场景："<file>" 的前 1-4 个字符（"<" / "<f" / "<fi" / "<fil"）
    return any(prefix.startswith(lowered) for prefix in _FILE_TAG_PREFIXES)


class AgentTextShaper:
    """一个 agent run 的 TEXT 流在发给作者之前的整理。

    - 和前一个角色的文字隔开：之前的文字没有以空行结束时，本 agent 的第一段文字前补空行
      （审计 P3-16：规划师的「…外形标签定死」和内容创作者的「我先确认三个剧本文件的当前
      内容。」粘成了一句）。
    - 同一个 agent 隔着工具调用的两段文字也隔开（I03：U094 一连五句「正在…」在保存的回复里
      首尾相连）。直播时工具卡片把它们分开，但存进历史、复制出去的是拼起来的一整段。以 ``<file``
      开头的一段（``<file>`` 正文）不补。
    - drop_english_narration（作者写中文时开启）：每段文字先攒着，看出是中文就立刻发；
      以英文为主、并且紧接着就调用工具的一小段（过程说明）丢掉；超过
      NARRATION_BUFFER_MAX_CHARS、或出现 ``<``（``<file>`` 正文）时照常发出。
    """

    def __init__(
        self,
        *,
        previous_text: str,
        drop_english_narration: bool,
        drop_cjk_narration: bool = False,
    ) -> None:
        self._previous_text = previous_text or ""
        self._drop_english_narration = drop_english_narration
        self._drop_cjk_narration = drop_cjk_narration and not drop_english_narration
        self._started = False
        self._buffer = ""
        self._passthrough = not (self._drop_english_narration or self._drop_cjk_narration)
        # 已发出文字的结尾（判断要不要补空行）与「上一段之后调用过工具」。
        self._tail = self._previous_text[-2:]
        self._after_tool_call = False

    @staticmethod
    def _separated(previous_tail: str, text: str) -> str:
        if previous_tail.strip() and not previous_tail.endswith("\n\n") and not text.startswith("\n\n"):
            separator = "\n" if previous_tail.endswith("\n") or text.startswith("\n") else "\n\n"
            return separator + text
        return text

    def _emit(self, text: str) -> str:
        if not text:
            return ""
        if not self._started:
            self._started = True
            if self._previous_text.strip() and not _is_file_tag_chunk(text):
                text = self._separated(self._tail, text)
        elif self._after_tool_call and not _is_file_tag_chunk(text):
            text = self._separated(self._tail, text)
        self._after_tool_call = False
        self._tail = (self._tail + text)[-2:]
        return text

    def feed(self, text: str) -> str:
        """收到一段 TEXT，返回现在该发出去的文字（可能为空）。"""
        if not text:
            return ""
        if self._passthrough:
            return self._emit(text)
        self._buffer += text
        stripped = self._buffer.lstrip()
        if not stripped:
            return ""
        cjk = len(_CJK_CHAR_RE.findall(self._buffer))
        if self._drop_english_narration:
            letters = len(_ASCII_LETTER_RE.findall(self._buffer))
            should_flush = (
                not _ASCII_LETTER_RE.match(stripped)
                or (cjk >= _CJK_FLUSH_MIN_CHARS and cjk * 2 > letters)
                or "<" in self._buffer
                or len(self._buffer) > NARRATION_BUFFER_MAX_CHARS
            )
        else:
            non_cjk_alpha = _count_non_cjk_alpha(self._buffer)
            should_flush = (
                not _CJK_CHAR_RE.match(stripped)
                or bool(_KANA_CHAR_RE.search(self._buffer))
                or (non_cjk_alpha >= _NON_CJK_ALPHA_FLUSH_MIN_CHARS and non_cjk_alpha > cjk)
                or "<" in self._buffer
                or len(self._buffer) > NARRATION_BUFFER_MAX_CHARS
            )
        if should_flush:
            self._passthrough = True
            buffered, self._buffer = self._buffer, ""
            return self._emit(buffered)
        return ""

    def end_segment(self, *, before_tool_call: bool) -> str:
        """一段文字结束（遇到非文字事件，或 run 结束），返回还没发出去的文字。

        before_tool_call=True 且攒着的是对应异语过程句时丢掉。之后的下一段重新判断。
        """
        buffered, self._buffer = self._buffer, ""
        self._passthrough = not (self._drop_english_narration or self._drop_cjk_narration)
        drop_buffered = bool(
            before_tool_call
            and buffered
            and (
                (self._drop_english_narration and is_english_process_narration(buffered))
                or (self._drop_cjk_narration and is_cjk_process_narration(buffered))
            )
        )
        emitted = "" if not buffered or drop_buffered else self._emit(buffered)
        if before_tool_call:
            self._after_tool_call = True
        return emitted
