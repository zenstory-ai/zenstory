"""
Helper functions for materials API.

Contains shared utility functions used across material library endpoints.
"""
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import defer
from sqlmodel import Session, col, select

from config.datetime_utils import utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.i18n import resolve_accept_language, resolve_user_language
from database import create_session
from models.material_models import IngestionJob, Novel
from services.material.ingestion_jobs_service import (
    REFUNDABLE_JOB_ERROR_CODES,
    IngestionJobsService,
)
from utils.logger import get_logger

logger = get_logger(__name__)


def _resolve_lang(
    accept_language: str | None,
    *,
    session: Session | None = None,
    user_id: str | None = None,
) -> str:
    """Resolve supported language code from Accept-Language with optional account-preference fallback."""
    if session is not None and user_id:
        return resolve_user_language(session, user_id, accept_language)
    return resolve_accept_language(accept_language)


def _get_novel_or_404(session: Session, novel_id: int, user_id: str) -> Novel:
    """
    Get novel with ownership and soft delete check.

    Args:
        session: Database session
        novel_id: Novel ID to retrieve
        user_id: User ID for ownership verification

    Returns:
        Novel instance if found and authorized

    Raises:
        APIException: 403 if novel not found, not owned by user, or soft deleted
    """
    novel = session.get(Novel, novel_id)
    if not novel or novel.user_id != user_id or novel.deleted_at is not None:
        raise APIException(error_code=ErrorCode.NOT_AUTHORIZED, status_code=403)
    return novel


def _query_novels_with_latest_jobs(
    session: Session,
    user_id: str,
    *,
    include_unsettled_failed: bool = False,
    defer_stage_progress: bool = False,
) -> list[tuple[Novel, IngestionJob | None]]:
    """Fetch user's non-deleted novels joined ONLY to each novel's latest IngestionJob.

    Avoids historical IngestionJob fanout and large error_details JSON loads. When
    ``include_unsettled_failed=True``, also retains older failed refundable jobs
    that still carry ``quota_charged`` so read-path refund reconciliation stays intact.
    """
    ranked_jobs = (
        select(
            IngestionJob.id.label("job_id"),
            IngestionJob.novel_id.label("novel_id"),
            func.row_number()
            .over(
                partition_by=IngestionJob.novel_id,
                order_by=(IngestionJob.created_at.desc(), IngestionJob.id.desc()),
            )
            .label("rn"),
        )
        .join(Novel, Novel.id == IngestionJob.novel_id)
        .where(Novel.user_id == user_id, Novel.deleted_at.is_(None))
        .subquery()
    )
    if include_unsettled_failed:
        join_filter = or_(
            ranked_jobs.c.rn == 1,
            and_(
                IngestionJob.status == "failed",
                col(IngestionJob.error_message).in_(REFUNDABLE_JOB_ERROR_CODES),
                col(IngestionJob.stage_progress).contains('"quota_charged"'),
            ),
        )
        selected_job_ids = (
            select(IngestionJob.id)
            .join(ranked_jobs, ranked_jobs.c.job_id == IngestionJob.id)
            .where(join_filter)
        )
    else:
        selected_job_ids = select(ranked_jobs.c.job_id).where(ranked_jobs.c.rn == 1)

    stmt = (
        select(Novel, IngestionJob)
        .options(defer(IngestionJob.error_details))
        .outerjoin(
            IngestionJob,
            and_(
                IngestionJob.novel_id == Novel.id,
                col(IngestionJob.id).in_(selected_job_ids),
            ),
        )
        .where(Novel.user_id == user_id, Novel.deleted_at.is_(None))
        .order_by(Novel.created_at.desc(), IngestionJob.created_at.desc(), IngestionJob.id.desc())
    )
    if defer_stage_progress:
        stmt = stmt.options(defer(IngestionJob.stage_progress))
    return list(session.exec(stmt).all())


async def _start_flow_deployment(
    file_path: str,
    novel_title: str,
    author: str | None,
    user_id: str,
    novel_id: int,
    job_id: int,
):
    """
    Start the novel ingestion flow via Prefect deployment.

    This async function triggers the Prefect flow for processing
    the uploaded novel. The flow runs asynchronously and does not
    block the API response.

    Args:
        file_path: Path to the uploaded novel file
        novel_title: Title of the novel
        author: Author name (optional)
        user_id: User ID who uploaded the novel
        novel_id: Novel ID in the database
        job_id: Exact ingestion job ID

    Returns:
        Flow run ID if successful, None if failed
    """
    def _get_target_job(session: Session) -> IngestionJob | None:
        job = session.get(IngestionJob, job_id)
        if job is None or job.novel_id != novel_id:
            return None
        return job

    def _mark_target_job_failed() -> None:
        session = create_session()
        try:
            target_job = _get_target_job(session)
            if not target_job:
                return

            IngestionJobsService().fail_job(
                session, target_job, error_code=ErrorCode.MATERIAL_DISPATCH_FAILED,
                stage="deployment_start", reason="deployment_start",
            )
        finally:
            session.close()

    def _mark_target_job_dispatched(flow_run_id: str) -> None:
        session = create_session()
        try:
            target_job = _get_target_job(session)
            if not target_job:
                return

            target_job.correlation_id = flow_run_id
            target_job.update_stage_progress(
                "queue",
                "processing",
                message="调度成功，等待工作流执行",
                flow_run_id=flow_run_id,
            )
            target_job.updated_at = utcnow()
            session.add(target_job)
            session.commit()
        finally:
            session.close()

    validation_session = create_session()
    try:
        if _get_target_job(validation_session) is None:
            logger.error(
                "Refusing material deployment for missing or mismatched job: "
                "novel_id=%s job_id=%s",
                novel_id,
                job_id,
            )
            return None
    finally:
        validation_session.close()

    try:
        from prefect.deployments import run_deployment

        logger.info(f"Starting novel ingestion deployment for user {user_id}: {novel_title}")

        # Create the deployment run and return immediately after Prefect accepts it.
        parameters = {
            "file_path": file_path,
            "user_id": user_id,
            "novel_title": novel_title,
            "author": author,
            "resume_from_checkpoint": True,
            "novel_id": novel_id,
            "job_id": job_id,
        }

        flow_run = await run_deployment(
            name="novel_ingestion_v3/novel_ingestion_v3",
            parameters=parameters,
            timeout=0,
            as_subflow=False,
        )
    except Exception as e:
        logger.error(f"Failed to start novel ingestion deployment: {e}", exc_info=True)
        try:
            _mark_target_job_failed()
        except Exception as db_err:
            logger.error(f"Failed to mark ingestion job as failed: {db_err}", exc_info=True)
        # In production, don't fallback to direct execution - fail fast and allow retry.
        return None

    logger.info(f"Novel ingestion deployment started: flow_run_id={flow_run.id}")
    try:
        _mark_target_job_dispatched(str(flow_run.id))
    except Exception as db_err:
        # Prefect accepting the run is authoritative. The V3 flow receives the
        # exact job_id and can repair correlation without a duplicate dispatch.
        logger.error(f"Failed to persist flow run correlation id: {db_err}", exc_info=True)
    return flow_run.id


__all__ = [
    "_get_novel_or_404",
    "_resolve_lang",
    "_start_flow_deployment",
]
