"""Slack #job-drafts publisher for review cards, in-thread PDF uploads, and crash recovery."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from job_agent.graph.state import WorkflowRunResult
from job_agent.slack.blocks import build_job_review_blocks
from job_agent.slack.client import SlackClient
from job_agent.slack.config import SlackConfig
from job_agent.storage.repository import JobRepository, StoredJob

if TYPE_CHECKING:
    from job_agent.graph.workflow import TailoringWorkflowRunner

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PublishedDraft:
    """Result metadata recorded after publishing a drafted job to Slack."""

    job_id: str
    thread_ts: str
    cv_file_id: str
    cover_letter_file_id: str


def _parse_fit_breakdown(raw_json: str | None) -> dict[str, Any]:
    """Safely parse StoredJob.fit_breakdown_json into a dict."""
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def build_card_kwargs_from_job(
    job: StoredJob,
    result: WorkflowRunResult | None = None,
) -> dict[str, Any]:
    """Extract normalized Block Kit card keyword arguments from a StoredJob and optional snapshot."""
    payload = (result.interrupt_payload or {}) if result is not None else {}
    state = (result.state or {}) if result is not None else {}
    posting = state.get("posting") or {}
    plan = state.get("plan") or {}

    fit_breakdown = state.get("fit_breakdown") or _parse_fit_breakdown(job.fit_breakdown_json)
    if not isinstance(fit_breakdown, dict):
        fit_breakdown = {}
    evidence = fit_breakdown.get("evidence") or {}
    if not isinstance(evidence, dict):
        evidence = {}

    job_summary = str(
        payload.get("job_summary")
        or (plan.get("job_summary") if isinstance(plan, dict) else "")
        or ""
    )
    fit_score = payload.get("fit_score", fit_breakdown.get("fit_score", job.fit_score))
    major_gaps_raw = (
        payload.get("major_gaps")
        if payload.get("major_gaps") is not None
        else state.get("major_gaps", evidence.get("major_gaps") or [])
    )
    major_gaps = [str(item) for item in (major_gaps_raw or [])]

    if "missing_posted_at" in payload:
        missing_posted_at = bool(payload["missing_posted_at"])
    elif "missing_posted_at" in state:
        missing_posted_at = bool(state["missing_posted_at"])
    elif "missing_posted_at" in fit_breakdown:
        missing_posted_at = bool(fit_breakdown["missing_posted_at"])
    else:
        missing_posted_at = job.posted_at is None

    remaining_warnings_raw = (
        payload.get("remaining_warnings")
        if payload.get("remaining_warnings") is not None
        else state.get("remaining_warnings") or []
    )
    remaining_warnings = [str(item) for item in (remaining_warnings_raw or [])]

    return {
        "company": str(payload.get("company") or posting.get("company") or job.company or "-"),
        "title": str(payload.get("title") or posting.get("title") or job.title),
        "location": str(payload.get("location") or posting.get("location") or job.location or "-"),
        "work_mode": str(
            payload.get("work_mode") or posting.get("work_mode") or job.work_mode.value
        ),
        "language": str(payload.get("language") or posting.get("language") or job.language),
        "apply_url": str(payload.get("apply_url") or posting.get("apply_url") or job.apply_url),
        "fit_score": float(fit_score) if fit_score is not None else None,
        "job_summary": job_summary,
        "description": str(posting.get("description") or job.description),
        "direct_matches": list(evidence.get("direct_matches") or []),
        "transferable_matches": list(evidence.get("transferable_matches") or []),
        "rationale": str(evidence.get("rationale") or ""),
        "major_gaps": major_gaps,
        "missing_posted_at": missing_posted_at,
        "remaining_warnings": remaining_warnings,
    }


def _resolve_pdf_paths(
    job: StoredJob,
    result: WorkflowRunResult | None = None,
) -> tuple[str, str]:
    payload = (result.interrupt_payload or {}) if result is not None else {}
    state = (result.state or {}) if result is not None else {}

    cv_pdf_path = payload.get("cv_pdf_path") or state.get("cv_pdf_path") or job.cv_pdf_path
    cover_letter_pdf_path = (
        payload.get("cover_letter_pdf_path")
        or state.get("cover_letter_pdf_path")
        or job.cover_letter_pdf_path
    )
    if not cv_pdf_path or not cover_letter_pdf_path:
        raise ValueError(
            f"Cannot publish job '{job.job_id}' to Slack without both CV and Cover Letter PDF paths."
        )
    return str(cv_pdf_path), str(cover_letter_pdf_path)


def publish_draft_to_slack(
    *,
    job: StoredJob,
    slack_client: SlackClient,
    repository: JobRepository,
    config: SlackConfig,
    result: WorkflowRunResult | None = None,
) -> PublishedDraft:
    """Post a drafted job's review card to #job-drafts, upload PDFs in-thread, and persist IDs."""
    cv_pdf_path, cover_letter_pdf_path = _resolve_pdf_paths(job, result)
    card_kwargs = build_card_kwargs_from_job(job, result)
    blocks = build_job_review_blocks(job_id=job.job_id, **card_kwargs)
    fallback_text = f"{card_kwargs['company']} — {card_kwargs['title']}"

    thread_ts = slack_client.post_message(
        channel=config.drafts_channel_id,
        text=fallback_text,
        blocks=blocks,
    )
    cv_file_id = slack_client.upload_pdf(
        channel=config.drafts_channel_id,
        thread_ts=thread_ts,
        file_path=cv_pdf_path,
        title=f"{card_kwargs['company']} — {card_kwargs['title']} (CV)",
    )
    cover_letter_file_id = slack_client.upload_pdf(
        channel=config.drafts_channel_id,
        thread_ts=thread_ts,
        file_path=cover_letter_pdf_path,
        title=f"{card_kwargs['company']} — {card_kwargs['title']} (Cover Letter)",
    )

    repository.update_job(
        job.job_id,
        slack_thread_ts=thread_ts,
        slack_cv_file_id=cv_file_id,
        slack_cover_letter_file_id=cover_letter_file_id,
    )
    return PublishedDraft(
        job_id=job.job_id,
        thread_ts=thread_ts,
        cv_file_id=cv_file_id,
        cover_letter_file_id=cover_letter_file_id,
    )


def publish_unposted_review_jobs(
    *,
    repository: JobRepository,
    slack_client: SlackClient,
    config: SlackConfig,
    results_by_job_id: Mapping[str, WorkflowRunResult] | None = None,
    runner: TailoringWorkflowRunner | None = None,
) -> list[PublishedDraft]:
    """Publish all Pending_Review jobs with slack_thread_ts IS NULL (including crash recovery)."""
    published: list[PublishedDraft] = []
    unposted_jobs = repository.list_unposted_review_jobs()

    for job in unposted_jobs:
        result: WorkflowRunResult | None = (
            results_by_job_id.get(job.job_id) if results_by_job_id is not None else None
        )
        if result is None and runner is not None and job.langgraph_thread_id:
            try:
                snapshot = runner.get_review_snapshot(job.langgraph_thread_id)
                if snapshot.state or snapshot.interrupt_payload:
                    result = snapshot
            except (RuntimeError, ValueError, OSError, KeyError) as exc:
                logger.warning(
                    "Could not load checkpoint snapshot for unposted job %s; falling back to StoredJob: %s",
                    job.job_id,
                    exc,
                )

        published.append(
            publish_draft_to_slack(
                job=job,
                slack_client=slack_client,
                repository=repository,
                config=config,
                result=result,
            )
        )

    return published
