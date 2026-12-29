"""文件树结构不变量的唯一权威实现。

这里集中放"父节点赋值是否合法"这类跨入口的规则。之所以要单独成模块：
REST 层（api/files.py）与 Agent 工具层（agent/tools/file_ops/crud.py）都要
做同一套校验，历史上各自写了一份，写法还不一致——Agent 那份漏了「parent
必须是 folder」，于是 AI 把章节挂到了普通文件下，而 GET /file-tree 只对
folder 递归子节点，导致刚写好的章节在文件树里彻底不可见。

放在 services/ 而不是 agent/ 下，是为了让 api/ 不必反向依赖 agent 包。
两个入口的差别只剩「异常怎么翻译」：本模块统一抛 ValueError，
REST 层捕获后转成带 error_code 的 APIException，Agent 工具层转成给模型看的
错误文本。规则本身只有这一份。
"""

import contextlib
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, literal, or_, tuple_
from sqlalchemy.orm import SessionTransaction, defer
from sqlmodel import Session, col, select

from config.datetime_utils import advance_timestamp, normalize_datetime_to_utc, utcnow
from models import File, Project
from models.file_model import FILE_TYPE_FOLDER
from utils.title_sequence import (
    MAX_FILE_ORDER as MAX_FILE_ORDER,
)
from utils.title_sequence import (
    extract_sequence_number_with_metadata,
    resolve_persisted_sequence_order,
    validate_persisted_file_order,
)

__all__ = [
    "FileRestoreConflictError",
    "FileRestoreNotFoundError",
    "MAX_FILE_ORDER",
    "ParentNotFoundError",
    "apply_file_title_and_order",
    "begin_file_creation_savepoint",
    "has_sibling_title_conflict",
    "is_descendant_of",
    "load_file_for_write",
    "load_live_subtree_postorder",
    "load_numbered_siblings",
    "lock_project_for_files",
    "place_sequence_number",
    "place_uploaded_chapters",
    "resolve_new_file_order",
    "restore_deleted_file",
    "validate_parent_assignment",
]


def begin_file_creation_savepoint(session: Session) -> SessionTransaction:
    """Keep canonical-folder repair inside the caller's PostgreSQL transaction savepoint."""
    return session.begin_nested()


def lock_project_for_files(
    session: Session, project_id: str, *, exclusive: bool = False
) -> Project | None:
    """Hold the PostgreSQL file-tree row gate until the caller ends its transaction.

    Creators/reorder share this gate; graph/deletion writers exclude them but
    remain compatible with ordinary version writers' FK KEY SHARE.
    """
    query = (
        select(Project)
        .where(Project.id == project_id)
        .with_for_update(read=not exclusive, key_share=exclusive)
    )
    return session.exec(query.execution_options(populate_existing=True)).first()


def load_live_subtree_postorder(session: Session, root: File) -> list[File]:
    """Load and lock the subtree under the caller's exclusive Project gate.

    The caller supplies a freshly loaded root and owns the transaction. Include
    that root even when deleted (Web re-delete compatibility), but descend only
    through active same-project children. UNION deduplicates IDs to terminate
    legacy cycles; the explicit DFS returns stable child-ID postorder once each.
    """
    subtree = select(File.id).where(
        File.id == root.id, File.project_id == root.project_id,
    ).cte("live_subtree", recursive=True)
    subtree = subtree.union(
        select(File.id).join(subtree, File.parent_id == subtree.c.id).where(
            File.project_id == root.project_id, File.is_deleted.is_(False),
        )
    )
    query = (
        select(File)
        .options(defer(File.content))
        .join(subtree, File.id == subtree.c.id)
        .order_by(File.id)
        .with_for_update(key_share=True, of=File)
    )
    rows = session.exec(query.execution_options(populate_existing=True)).all()

    by_id = {row.id: row for row in rows}
    children: dict[str, list[str]] = {}
    for row in rows:
        if row.parent_id is not None:
            children.setdefault(row.parent_id, []).append(row.id)

    postorder: list[File] = []
    visited: set[str] = set()
    stack = [(root.id, False)] if rows else []
    while stack:
        file_id, expanded = stack.pop()
        if expanded:
            postorder.append(by_id[file_id])
        elif file_id not in visited:
            visited.add(file_id)
            stack.append((file_id, True))
            stack.extend((child_id, False) for child_id in reversed(children.get(file_id, [])))
    return postorder


class ParentNotFoundError(ValueError):
    """父节点不存在/跨项目/已删除。

    继承 ValueError，Agent 工具层沿用原有的 `except ValueError` 捕获即可；
    REST 层用它区分出 FILE_NOT_FOUND，其余不变量违例仍是 VALIDATION_ERROR，
    保持既有 REST 契约不变。
    """


def is_descendant_of(
    session: Session,
    file_id: str,
    candidate_parent_id: str | None,
    *,
    refresh_nodes: bool = False,
) -> bool:
    """判断 candidate_parent_id 是否落在 file_id 的后代链上（含 candidate 就是 file_id 本身）。

    从候选父节点沿 parent_id 一路向上走，若途中撞见 file_id，说明把 file_id
    挂到候选父节点下会成环。visited 集合保证历史脏数据里已存在的环不会把
    这里打成死循环。
    """
    if not candidate_parent_id:
        return False
    if candidate_parent_id == file_id:
        return True

    # Single recursive CTE reading only (id, parent_id) — always reads fresh DB state,
    # avoiding N+1 full-row fetches (and File.content TOAST loads). UNION breaks cycles.
    del refresh_nodes
    ancestors = (
        select(File.id.label("id"), File.parent_id.label("parent_id"))
        .where(File.id == candidate_parent_id)
        .cte("file_ancestors", recursive=True)
    )
    ancestors = ancestors.union(
        select(File.id, File.parent_id).join(ancestors, File.id == ancestors.c.parent_id)
    )
    hit = session.exec(
        select(literal(1))
        .select_from(ancestors)
        .where(or_(ancestors.c.id == file_id, ancestors.c.parent_id == file_id))
        .limit(1)
    ).first()
    return hit is not None


def validate_parent_assignment(
    session: Session,
    project_id: str,
    parent_id: str | None,
    *,
    moving_file_id: str | None = None,
    refresh_parent: bool = False,
) -> str | None:
    """校验父节点赋值的全部不变量。

    - parent 必须存在、未删除、属于同一项目
    - parent 必须是 folder
    - 移动文件时不能把它挂到自己或自己的后代下（成环）

    Returns:
        校验通过的 parent_id（parent_id 为 None 时原样返回 None）。

    Raises:
        ValueError: 任一不变量不满足。第一项（不存在/跨项目/已删除）与后两项
            在 REST 层对应不同的 error_code，调用方靠 `not_found` 属性区分，
            见 ParentNotFoundError。
    """
    if parent_id is None:
        return None

    parent = session.get(File, parent_id, populate_existing=refresh_parent)
    if not parent or parent.is_deleted or parent.project_id != project_id:
        raise ParentNotFoundError(
            f"Parent file {parent_id} not found in project {project_id}"
        )

    if parent.file_type != FILE_TYPE_FOLDER:
        raise ValueError(
            f"Parent file {parent_id} is not a folder "
            f"(file_type={parent.file_type}); 文件只能挂在文件夹下"
        )

    if moving_file_id and is_descendant_of(
        session, moving_file_id, parent_id, refresh_nodes=refresh_parent,
    ):
        raise ValueError("不能把文件移动到它自己或它的子节点下")

    return parent_id


def load_numbered_siblings(
    session: Session,
    project_id: str,
    parent_id: str | None,
    file_type: str,
) -> list[tuple[int, int]]:
    """同一父节点下同类型、未删除且带序号的兄弟：(文件树实际使用的 order, 序号)。"""
    rows = session.exec(
        select(File.order, File.title, File.file_metadata).where(
            File.project_id == project_id,
            File.parent_id == parent_id,
            File.file_type == file_type,
            File.is_deleted.is_(False),
        )
    ).all()
    numbered: list[tuple[int, int]] = []
    for order, title, raw_metadata in rows:
        try:
            metadata = json.loads(raw_metadata) if raw_metadata else None
        except ValueError:
            metadata = None
        number = extract_sequence_number_with_metadata(title, metadata, file_type=file_type)
        if number is not None:
            numbered.append((order or number, number))
    return numbered


def place_sequence_number(number: int, siblings: Sequence[tuple[int, int]]) -> int:
    """带序号的新文件插到兄弟 (order, 序号) 之间次序颠倒最少的位置，不改动任何已有文件。

    个别兄弟错位或被作者手动移走时，位置由其余兄弟决定；同样好的位置取最靠后的一个。
    兄弟的 order 与序号一致时结果就是序号本身。前面兄弟的 order 已经后移时，按同样的
    偏移量后移（中间跳过的序号仍有位置）；两个兄弟之间没有空位时与后一个取相同的 order，
    由 ``build_sequence_sort_key`` 的序号次序排在它前面。
    """
    placed = validate_persisted_file_order(number)
    rows = sorted(siblings)
    # 颠倒数 = 排在前面的较大序号 + 排在后面的较小序号。
    cut, inversions = 0, sum(n < number for _, n in rows)
    fewest = inversions
    for index, (_, n) in enumerate(rows, start=1):
        inversions += (n > number) - (n < number)
        if inversions <= fewest:
            cut, fewest = index, inversions

    low_order = rows[cut - 1][0] if cut else None
    if low_order is not None:
        # 偏移量取序号最近、且结果不落到插入点之前的较小序号；插入点前一个兄弟总能满足。
        lower = sorted(((n, order) for order, n in rows[:cut] if n <= number), reverse=True)
        shifted = next(p for n, order in lower if (p := order + number - n) >= low_order)
        placed = min(max(number, shifted), MAX_FILE_ORDER)
    if cut == len(rows) or placed < rows[cut][0]:
        return placed
    high_order = rows[cut][0]
    last_free = high_order - 1
    # order 为 0 表示「未指定」，不能当作一个位置。
    if low_order is not None and last_free > low_order and last_free != 0:
        return last_free
    return high_order


def place_uploaded_chapters(
    numbers: Sequence[int | None],
    siblings: Sequence[tuple[int, int]],
    append_order: int,
    after_drafts: int | None = None,
) -> list[int]:
    """一份稿子拆出的各章（按原稿先后给出序号，没有序号的为 None）要落库的 order。

    原稿的先后优先于序号：序号逐章递增时才按序号就位（见 place_sequence_number），
    没有序号的跟在原稿的前一章后面，单独一处写错的序号当作没有序号，相邻的同号是同一章的几部分。
    序号回头，或者从头开始且大半与已有章节重号（同一份稿子
    再导入一次）时，序号说明不了位置，整份按原稿顺序接在末尾。
    ``append_order`` 是目录末尾的下一个 order；``after_drafts`` 只看正文，接在后面的章节用它，
    同一目录里的大纲不把正文隔开。
    """
    numbers = _without_mistyped(numbers)
    numbered = [number for number in numbers if number is not None]
    increasing = all(a <= b for a, b in zip(numbered, numbered[1:], strict=False))
    # 每一章都有自己的序号时，序号之间的空位留给以后补传的章节；否则逐章连续排。
    one_each = len(set(numbered)) == len(numbers)
    existing = {n for _, n in siblings}
    # 从中间开始的几章（修订过的第 5～8 章）仍按序号放在原来那几章旁边。
    repeats_existing = (
        len(numbers) > 1
        and bool(numbered and existing)
        and numbered[0] == min(existing)
        and sum(n in existing for n in numbered) * 2 >= len(numbered)
    )
    # 目录里没有带序号的兄弟时，夹着序章、番外的稿子也直接连续排，每章的 order 各不相同。
    nothing_to_fit = not siblings and not one_each
    if not numbered or not increasing or repeats_existing or nothing_to_fit:
        start = append_order
        if len(numbers) > 1:
            # order 为 0 表示「未指定」，会被读成标题里的序号；多章连续排时要避开。
            start = max(start, 1)
            if numbered and not siblings:
                # 只传了后半部时，给以后补传的前半部留出位置。
                start = max(start, numbered[0])
        return [validate_persisted_file_order(start + index) for index in range(len(numbers))]

    if existing and numbered[0] > max(existing):
        # 接在后面的一卷：排在所有正文之后，上一卷末尾没有序号的番外也在它前面。
        start = max(after_drafts or append_order, place_sequence_number(numbered[0], siblings))
        offsets = [n - numbered[0] for n in numbered] if one_each else range(len(numbers))
        return [validate_persisted_file_order(start + offset) for offset in offsets]

    placed_siblings = list(siblings)
    placed: list[int | None] = []
    previous: int | None = None
    last_number = max(existing, default=0)
    for number in numbers:
        if number is not None:
            if existing and number > last_number:
                # 从这一章起接在后面：上一卷末尾没有序号的番外也在它前面。
                previous = validate_persisted_file_order(
                    max(after_drafts or 0, place_sequence_number(number, placed_siblings))
                )
                after_drafts = previous + 1
                last_number = number
            else:
                previous = place_sequence_number(number, placed_siblings)
            placed_siblings.append((previous, number))
        placed.append(previous)
    before_first = next(order for order in placed if order is not None) - 1 or -1
    return [before_first if order is None else order for order in placed]


def _without_mistyped(numbers: Sequence[int | None]) -> list[int | None]:
    """1、2、30、4 里的 30：前后两章仍然递增，只有它对不上。"""
    known = [(index, number) for index, number in enumerate(numbers) if number is not None]
    result = list(numbers)
    for (_, before), (index, number), (_, after) in zip(known, known[1:], known[2:], strict=False):
        if before < after and not before <= number <= after:
            result[index] = None
    return result


def resolve_new_file_order(
    session: Session,
    project_id: str,
    parent_id: str | None,
    *,
    title: str,
    metadata: Mapping[str, Any] | None,
    file_type: str,
    requested_order: int | None,
) -> int:
    """新建文件时要落库的 order。Web 与 Agent API 的建文件入口共用这一份。

    - 非零显式 order 是调用方提供的结构化事实，原样保留（含负数）。
    - order 未给或为零时，序号先取类型兼容的 metadata，再取标题开头的序号，
      并按同类兄弟的序号定位（见 place_sequence_number）。
    - 都没有：排到同一父节点下现有兄弟的末尾。
    """
    if requested_order not in (None, 0):
        return resolve_persisted_sequence_order(
            requested_order,
            title=title,
            metadata=metadata,
            file_type=file_type,
        )

    sequence_number = extract_sequence_number_with_metadata(
        title, metadata, file_type=file_type,
    )
    if sequence_number is not None:
        siblings = load_numbered_siblings(session, project_id, parent_id, file_type)
        placed = place_sequence_number(sequence_number, siblings)
        if not siblings or any(number >= sequence_number for _, number in siblings):
            return placed

    last_order = select(func.max(File.order)).where(
        File.project_id == project_id,
        File.parent_id == parent_id,
        File.is_deleted.is_(False),
    )
    if sequence_number is not None:
        last_order = last_order.where(File.file_type == file_type)
    max_order = session.exec(last_order).one()
    append_order = validate_persisted_file_order(0 if max_order is None else int(max_order) + 1)
    # 比已有序号都大的新章节接在同类文件的最后，末尾没有序号的番外也在它前面。
    return append_order if sequence_number is None else max(placed, append_order)


def has_sibling_title_conflict(
    session: Session,
    *,
    project_id: str,
    parent_id: str | None,
    title: str,
    exclude_file_id: str | None = None,
) -> bool:
    """检查同一目录下是否存在同名的未删除兄弟文件。"""
    query = select(File.id).where(
        File.project_id == project_id,
        File.parent_id == parent_id,
        File.title == title,
        File.is_deleted.is_(False),
    )
    if exclude_file_id is not None:
        query = query.where(File.id != exclude_file_id)
    return session.exec(query).first() is not None


def apply_file_title_and_order(file: File, new_title: str) -> None:
    """更新文件标题并按既有规则同步序号排序。"""
    file.title = new_title
    file.order = resolve_persisted_sequence_order(
        file.order,
        title=new_title,
        metadata=file.get_metadata(),
        file_type=file.file_type,
    )


class FileRestoreNotFoundError(LookupError):
    """Target file for restore does not exist."""


class FileRestoreConflictError(ValueError):
    """Restore cannot complete due to missing live parent or sibling title conflict."""


def load_file_for_write(
    session: Session,
    file_id: str,
    *,
    defer_content: bool = False,
) -> File | None:
    """读取待写入的文件行（PostgreSQL FOR NO KEY UPDATE 行锁）。"""
    query = select(File).where(File.id == file_id).with_for_update(key_share=True)
    if defer_content:
        query = query.options(defer(File.content))
    return session.exec(query.execution_options(populate_existing=True)).first()


def _collect_deleted_descendants(
    session: Session,
    project_id: str,
    root_id: str,
    target_stamp: datetime,
) -> list[File]:
    descendants: list[File] = []
    frontier = [root_id]
    seen = {root_id}
    while frontier:
        query = (
            select(File)
            .options(defer(File.content))
            .where(
                File.project_id == project_id,
                col(File.parent_id).in_(frontier),
                File.is_deleted.is_(True),
            )
            .with_for_update(key_share=True)
        )
        rows = session.exec(query.execution_options(populate_existing=True)).all()
        frontier = []
        for row in rows:
            if (
                row.id not in seen
                and row.deleted_at is not None
                and normalize_datetime_to_utc(row.deleted_at) == target_stamp
            ):
                seen.add(row.id)
                descendants.append(row)
                if row.file_type == FILE_TYPE_FOLDER:
                    frontier.append(row.id)
    return descendants


def _ensure_no_live_title_conflicts(session: Session, project_id: str, items: list[File]) -> None:
    if not items:
        return

    root_titles = sorted({item.title for item in items if item.parent_id is None})
    nested_pairs = sorted({(item.parent_id, item.title) for item in items if item.parent_id is not None})

    clauses = []
    if root_titles:
        clauses.append(and_(File.parent_id.is_(None), col(File.title).in_(root_titles)))
    if nested_pairs:
        clauses.append(tuple_(File.parent_id, File.title).in_(nested_pairs))
    if not clauses:
        return

    live_rows = session.exec(
        select(File.id, File.parent_id, File.title).where(
            File.project_id == project_id,
            File.is_deleted.is_(False),
            or_(*clauses),
        )
    ).all()
    if not live_rows:
        return

    live_by_key: dict[tuple[str | None, str], set[str]] = {}
    for clash_id, clash_parent_id, clash_title in live_rows:
        live_by_key.setdefault((clash_parent_id, clash_title), set()).add(clash_id)

    for item in items:
        clash_ids = live_by_key.get((item.parent_id, item.title))
        if clash_ids and (len(clash_ids) > 1 or item.id not in clash_ids):
            raise FileRestoreConflictError(
                f"原位置已存在同名文件《{item.title}》，请先改名后再恢复"
            )


def restore_deleted_file(
    session: Session,
    *,
    file_id: str,
    user_id: str,
    verify_ownership: Callable[[str], None],
    chat_message_id: str | None = None,
    tool_use_id: str | None = None,
) -> dict[str, Any]:
    """Restore a soft-deleted file (and descendants stamped with the same deletion timestamp)."""
    from services.chat_tool_cards import read_delete_card_deleted_at, record_delete_card_restored

    file = session.get(File, file_id)
    if not file:
        raise FileRestoreNotFoundError(file_id)
    verify_ownership(file.project_id)
    project_id = file.project_id

    card_deleted_at = (
        read_delete_card_deleted_at(
            session,
            user_id=user_id,
            project_id=project_id,
            file_id=file_id,
            message_id=chat_message_id,
            tool_use_id=tool_use_id,
        )
        if chat_message_id and tool_use_id
        else None
    )

    lock_project_for_files(session, project_id, exclusive=True)
    with contextlib.nullcontext():
        file = load_file_for_write(session, file_id)
        if not file:
            raise FileRestoreNotFoundError(file_id)
        verify_ownership(file.project_id)

        if not file.is_deleted:
            # Canonical root folders (e.g. `{project_id}-draft-folder`) may be auto-repaired live
            # before the user clicks Restore on the folder's delete card; still recover descendants
            # stamped with that card's exact `deleted_at`.
            restored_stamp = card_deleted_at
            targets = (
                _collect_deleted_descendants(
                    session, project_id, file.id, card_deleted_at
                )
                if file.file_type == FILE_TYPE_FOLDER and card_deleted_at is not None
                else []
            )
        else:
            if file.parent_id is not None:
                parent = session.get(File, file.parent_id, populate_existing=True)
                if (
                    not parent
                    or parent.is_deleted
                    or parent.project_id != project_id
                    or parent.file_type != FILE_TYPE_FOLDER
                ):
                    raise FileRestoreConflictError("上级文件夹不存在或已删除，无法恢复到原位置")
            restored_stamp = (
                normalize_datetime_to_utc(file.deleted_at) if file.deleted_at is not None else None
            )
            targets = [file]
            if file.file_type == FILE_TYPE_FOLDER and restored_stamp is not None:
                targets.extend(
                    _collect_deleted_descendants(
                        session, project_id, file.id, restored_stamp
                    )
                )

        restored_title = file.title
        if targets:
            _ensure_no_live_title_conflicts(session, project_id, targets)
            now = utcnow()
            for item in targets:
                item.is_deleted = False
                item.deleted_at = None
                item.updated_at = advance_timestamp(item.updated_at, now=now)
                session.add(item)
            restored_ids = [item.id for item in targets]
            already_restored = False
            session.commit()
        else:
            restored_ids = []
            already_restored = True

    if chat_message_id and tool_use_id:
        record_delete_card_restored(
            session,
            user_id=user_id,
            project_id=project_id,
            file_id=file_id,
            message_id=chat_message_id,
            tool_use_id=tool_use_id,
            restored_deleted_at=restored_stamp,
        )

    return {
        "id": file_id,
        "title": restored_title,
        "restored": True,
        "already_restored": already_restored,
        "restored_count": len(restored_ids),
        "file_ids": restored_ids,
    }
