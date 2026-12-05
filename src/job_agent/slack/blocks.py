"""Deterministic Slack Block Kit card builders for #job-drafts review and finalization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from job_agent.graph.nodes import resolve_job_summary
from job_agent.schemas.jobs import ApplicationStatus

APPROVE_ACTION_ID = "job_approve"
DISMISS_ACTION_ID = "job_dismiss"
NO_MAJOR_GAPS_TEXT = "No major gaps flagged"
APPROVED_BADGE_TEXT = "✅ Approved (Ready to Submit)"
DISMISSED_BADGE_TEXT = "❌ Dismissed (Rejected)"
MISSING_POSTED_AT_WARNING = (
    "⚠️ Posting date was missing from the source; freshness could not be verified."
)
_HEADER_MAX_CHARS = 150
_SECTION_TEXT_MAX_CHARS = 3000


def _truncate_mrkdwn(text: str, max_chars: int = _SECTION_TEXT_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return f"{text[: max_chars - 3]}..."


def _format_transferable_item(item: str | Mapping[str, Any]) -> str:
    if isinstance(item, Mapping):
        required = str(item.get("required_skill") or "").strip()
        evidence = str(item.get("candidate_evidence") or "").strip()
        if required and evidence:
            return f"{required} ← {evidence}"
        return required or evidence
    return str(item).strip()


def _format_fit_summary(
    *,
    direct_matches: Sequence[str],
    transferable_matches: Sequence[str | Mapping[str, Any]],
    rationale: str,
) -> str:
    lines: list[str] = []
    cleaned_direct = [item.strip() for item in direct_matches if item.strip()]
    if cleaned_direct:
        lines.append(f"• *Direct:* {', '.join(cleaned_direct)}")

    cleaned_transferable = [
        formatted
        for item in transferable_matches
        if (formatted := _format_transferable_item(item))
    ]
    if cleaned_transferable:
        lines.append(f"• *Transferable:* {'; '.join(cleaned_transferable)}")

    cleaned_rationale = " ".join(rationale.split())
    if cleaned_rationale:
        lines.append(cleaned_rationale)

    if not lines:
        return "Fit summary unavailable."
    return "\n".join(lines)


def _format_major_gaps(major_gaps: Sequence[str]) -> str:
    cleaned_gaps = [gap.strip() for gap in major_gaps if gap.strip()]
    if not cleaned_gaps:
        return NO_MAJOR_GAPS_TEXT
    return "\n".join(f"• {gap}" for gap in cleaned_gaps)


def _build_card_body_blocks(
    *,
    company: str,
    title: str,
    location: str,
    work_mode: str,
    language: str,
    fit_score: float | None,
    job_summary: str,
    description: str,
    direct_matches: Sequence[str],
    transferable_matches: Sequence[str | Mapping[str, Any]],
    rationale: str,
    major_gaps: Sequence[str],
    missing_posted_at: bool,
    remaining_warnings: Sequence[str],
) -> list[dict[str, Any]]:
    header_text = f"{company.strip()} — {title.strip()}"[:_HEADER_MAX_CHARS]
    score_text = f"{fit_score:.1f}/10" if fit_score is not None else "N/A"
    metadata_text = (
        f"{location.strip()} · {work_mode.strip()} · {language.strip().upper()} · Fit: {score_text}"
    )

    resolved_summary = resolve_job_summary(job_summary, description)
    if not resolved_summary:
        resolved_summary = "No job summary available."

    fit_summary_text = _format_fit_summary(
        direct_matches=direct_matches,
        transferable_matches=transferable_matches,
        rationale=rationale,
    )
    major_gaps_text = _format_major_gaps(major_gaps)

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": metadata_text}],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _truncate_mrkdwn(f"*Job Summary*\n{resolved_summary}"),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _truncate_mrkdwn(
                    f"*Fit Summary*\n{fit_summary_text}\n*Major Gaps*\n{major_gaps_text}"
                ),
            },
        },
    ]

    warning_lines: list[str] = []
    if missing_posted_at:
        warning_lines.append(MISSING_POSTED_AT_WARNING)
    for warning in remaining_warnings:
        cleaned_warning = warning.strip()
        if cleaned_warning:
            warning_lines.append(f"⚠️ {cleaned_warning}")

    if warning_lines:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": _truncate_mrkdwn("*Warnings*\n" + "\n".join(warning_lines)),
                },
            }
        )

    return blocks


def _build_apply_button(apply_url: str) -> dict[str, Any] | None:
    cleaned_url = apply_url.strip()
    if not cleaned_url:
        return None
    return {
        "type": "button",
        "text": {"type": "plain_text", "text": "Apply ↗"},
        "url": cleaned_url,
    }


def build_job_review_blocks(
    *,
    job_id: str,
    company: str,
    title: str,
    location: str,
    work_mode: str,
    language: str,
    apply_url: str,
    fit_score: float | None = None,
    job_summary: str = "",
    description: str = "",
    direct_matches: Sequence[str] = (),
    transferable_matches: Sequence[str | Mapping[str, Any]] = (),
    rationale: str = "",
    major_gaps: Sequence[str] = (),
    missing_posted_at: bool = False,
    remaining_warnings: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Build the active Block Kit review card with Apply, Approve, and Dismiss actions."""
    blocks = _build_card_body_blocks(
        company=company,
        title=title,
        location=location,
        work_mode=work_mode,
        language=language,
        fit_score=fit_score,
        job_summary=job_summary,
        description=description,
        direct_matches=direct_matches,
        transferable_matches=transferable_matches,
        rationale=rationale,
        major_gaps=major_gaps,
        missing_posted_at=missing_posted_at,
        remaining_warnings=remaining_warnings,
    )

    action_elements: list[dict[str, Any]] = []
    apply_button = _build_apply_button(apply_url)
    if apply_button is not None:
        action_elements.append(apply_button)

    action_elements.extend(
        [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Approve"},
                "style": "primary",
                "action_id": APPROVE_ACTION_ID,
                "value": job_id,
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Dismiss"},
                "style": "danger",
                "action_id": DISMISS_ACTION_ID,
                "value": job_id,
            },
        ]
    )
    blocks.append({"type": "actions", "elements": action_elements})
    return blocks


def build_finalized_job_blocks(
    *,
    final_status: ApplicationStatus | str,
    company: str,
    title: str,
    location: str,
    work_mode: str,
    language: str,
    apply_url: str,
    fit_score: float | None = None,
    job_summary: str = "",
    description: str = "",
    direct_matches: Sequence[str] = (),
    transferable_matches: Sequence[str | Mapping[str, Any]] = (),
    rationale: str = "",
    major_gaps: Sequence[str] = (),
    missing_posted_at: bool = False,
    remaining_warnings: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Build the finalized Block Kit card replacing Approve/Dismiss with a static status badge."""
    status = ApplicationStatus(final_status)
    if status == ApplicationStatus.READY_TO_SUBMIT:
        badge = APPROVED_BADGE_TEXT
    elif status == ApplicationStatus.REJECTED:
        badge = DISMISSED_BADGE_TEXT
    else:
        raise ValueError(f"Unsupported finalized status for Slack card: {status.value!r}")

    blocks = _build_card_body_blocks(
        company=company,
        title=title,
        location=location,
        work_mode=work_mode,
        language=language,
        fit_score=fit_score,
        job_summary=job_summary,
        description=description,
        direct_matches=direct_matches,
        transferable_matches=transferable_matches,
        rationale=rationale,
        major_gaps=major_gaps,
        missing_posted_at=missing_posted_at,
        remaining_warnings=remaining_warnings,
    )
    blocks.append(
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Status:* {badge}"},
        }
    )

    apply_button = _build_apply_button(apply_url)
    if apply_button is not None:
        blocks.append({"type": "actions", "elements": [apply_button]})

    return blocks
