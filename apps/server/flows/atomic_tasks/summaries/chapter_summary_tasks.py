"""
章节摘要任务

核心任务:
- generate_chapter_summary_task: 生成章节摘要
- update_chapter_summary_task: 回写章节摘要到数据库
"""

from typing import Any

from prefect import get_run_logger

from flows.database_session import get_db_session
from flows.utils import (
    api_task,
    call_material_llm,
    database_task,
    get_material_llm_client,
)
from flows.utils.helpers.exceptions import LLMOutputError, ValidationError
from prompts import create_chapter_summary_prompt
from services.material.chapters_service import ChaptersService


def _unwrap_plain_summary(content: str) -> str | None:
    """Extract plain-text summary when the model omitted the JSON wrapper on a complete stop.

    Refuses anything containing JSON braces or code-fence syntax after outer fence unwrap,
    so malformed JSON or partial fenced payloads still fail fast.
    """
    text = content.strip()
    if not text:
        return None
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].strip() in {"```", "```text", "```txt", "```markdown", "```md"} and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    if not text or "{" in text or "}" in text or "```" in text:
        return None
    return text


@api_task(name="generate_chapter_summary", retries=3)
def generate_chapter_summary_task(
    chapter_id: int,
) -> dict[str, Any]:
    """
    生成章节摘要

    Args:
        chapter_id: 章节ID

    Returns:
        Dict: 摘要生成结果
    """
    logger = get_run_logger()

    logger.info(f"[章节摘要] 开始处理章节 {chapter_id}")

    # 获取章节内容
    with get_db_session() as db:
        svc = ChaptersService()
        ch_fields = svc.get_chapter_core_fields(db, chapter_id)
        if not ch_fields:
            raise ValueError(f"章节 {chapter_id} 不存在")

        chapter_content = ch_fields["content"]
        chapter_title = ch_fields["title"]
        chapter_number = ch_fields["number"]

        logger.info(
            f"[章节摘要] 章节信息: chapter_id={chapter_id}, "
            f"number={chapter_number}, title='{chapter_title}', "
            f"content_length={len(chapter_content)}"
        )

    # 构建系统提示词
    system_prompt = create_chapter_summary_prompt()

    # 调用 LLM
    user_message = f"""
章节序号: 第 {chapter_number} 章
章节标题: {chapter_title}

章节内容:
{chapter_content}

请严格只输出 JSON 对象：{{"summary": "本章摘要"}}
"""

    logger.info(f"[章节摘要] 调用 LLM: chapter_id={chapter_id}")

    response = call_material_llm(
        messages=[{"role": "user", "content": user_message}],
        system_prompt=system_prompt,
        usage_chapter_id=chapter_id,
        reasoning_effort="low",
    )

    # 提取 JSON，并对完整结束（finish_reason=stop）的纯文本摘要做零成本校验兜底
    client = get_material_llm_client()
    from flows.utils.validators.data import (
        CHAPTER_SUMMARY_HARD_MAX,
        CHAPTER_SUMMARY_SOFT_MAX,
        validate_chapter_summary_data,
    )

    logger.debug(f"[章节摘要] 开始解析 LLM 响应: chapter_id={chapter_id}")

    try:
        data = client.extract_json_from_response(response)
        logger.debug(f"[章节摘要] JSON 解析成功: chapter_id={chapter_id}")
    except LLMOutputError as error:
        plain_summary = (
            _unwrap_plain_summary(response.content)
            if response.finish_reason == "stop"
            else None
        )
        recovered: dict[str, Any] | None = None
        if plain_summary is not None:
            candidate = {"summary": plain_summary}
            try:
                # 没有 JSON 结构可证明这是摘要，仍按较严的篇幅接收。
                validate_chapter_summary_data(candidate, max_length=CHAPTER_SUMMARY_SOFT_MAX)
            except ValidationError:
                recovered = None
            else:
                recovered = candidate
        if recovered is None:
            logger.error(
                f"[章节摘要] JSON 解析失败: chapter_id={chapter_id}, "
                f"error_type={type(error).__name__}, response_length={len(response.content)}"
            )
            raise
        logger.warning(
            f"[章节摘要] LLM 返回纯文本摘要，已按校验规则接收: chapter_id={chapter_id}, "
            f"response_length={len(response.content)}"
        )
        data = recovered
    except Exception as error:
        logger.error(
            f"[章节摘要] JSON 解析失败: chapter_id={chapter_id}, "
            f"error_type={type(error).__name__}, response_length={len(response.content)}"
        )
        raise

    # 验证数据：只有正常结束的回复才放宽篇幅，被截断后修复出来的 JSON 不算完整摘要
    max_length = (
        CHAPTER_SUMMARY_HARD_MAX if response.finish_reason == "stop" else CHAPTER_SUMMARY_SOFT_MAX
    )
    try:
        validate_chapter_summary_data(data, max_length=max_length)
        if len(data["summary"]) > CHAPTER_SUMMARY_SOFT_MAX and len(data["summary"]) >= len(chapter_content):
            raise ValidationError("章节摘要不短于原文，疑似复述正文")
    except Exception as error:
        logger.error(
            f"[章节摘要] 验证失败: chapter_id={chapter_id}, "
            f"error_type={type(error).__name__}"
        )
        raise

    summary_text = data["summary"]
    if len(summary_text) > CHAPTER_SUMMARY_SOFT_MAX:
        logger.warning(
            f"[章节摘要] 摘要超过建议篇幅，已保留: chapter_id={chapter_id}, "
            f"summary_length={len(summary_text)}"
        )

    logger.info(
        f"[章节摘要] 完成: chapter_id={chapter_id}, "
        f"summary_length={len(summary_text)}"
    )

    return {
        "chapter_id": chapter_id,
        "summary": summary_text,
    }


@database_task(name="update_chapter_summary", retries=2)
def update_chapter_summary_task(
    chapter_id: int,
    summary: str,
) -> dict[str, Any]:
    """
    回写章节摘要到数据库

    Args:
        chapter_id: 章节ID
        summary: 摘要内容

    Returns:
        Dict: 更新结果
    """
    logger = get_run_logger()

    logger.info(
        f"[章节摘要更新] 开始: chapter_id={chapter_id}, "
        f"summary_length={len(summary)}"
    )

    with get_db_session() as db:
        svc = ChaptersService()
        exists = svc.get_by_id(db, chapter_id)
        if not exists:
            raise ValueError(f"章节 {chapter_id} 不存在")
        svc.save_summary(db, chapter_id, summary)

    logger.info(f"[章节摘要更新] 完成: chapter_id={chapter_id}")

    return {
        "chapter_id": chapter_id,
        "updated": True,
    }
