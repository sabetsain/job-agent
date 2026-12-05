"""Slack Bolt interactive handlers for #job-drafts threads, Approve/Dismiss, and /add-job."""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import httpx
from slack_bolt import App

from job_agent.graph.nodes import WORKSHOPPING_MESSAGE
from job_agent.graph.workflow import TailoringWorkflowRunner
from job_agent.llm.client import StructuredLLMClient
from job_agent.pipeline import submit_manual_job
from job_agent.rendering.compiler import DocumentCompiler
from job_agent.schemas.jobs import ApplicationStatus
from job_agent.schemas.preferences import JobPreferences
from job_agent.schemas.profile import MasterProfile
from job_agent.scoring.scorer import score_single_job
from job_agent.slack.blocks import (
    APPROVE_ACTION_ID,
    DISMISS_ACTION_ID,
    build_finalized_job_blocks,
)
from job_agent.slack.client import SlackClient
from job_agent.slack.config import SlackConfig
from job_agent.slack.publisher import build_card_kwargs_from_job, publish_draft_to_slack
from job_agent.sources.manual import ManualDropError
from job_agent.storage.repository import JobRepository

logger = logging.getLogger(__name__)

BUSY_THREAD_MESSAGE = (
    "Still working on your previous message in this thread — please wait a moment."
)
ADDING_JOB_MESSAGE = "Adding and evaluating job..."
ADD_JOB_COMMAND = "/add-job"
_FINALIZED_STATUSES = frozenset(
    {ApplicationStatus.READY_TO_SUBMIT, ApplicationStatus.REJECTED}
)
_MAX_DERIVED_TITLE_CHARS = 120
_LOCATION_LINE_RE = re.compile(r"^\s*location\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def _is_url_input(raw_text: str) -> bool:
    """Return True when the trimmed slash command input is a single http(s) URL."""
    stripped = raw_text.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        return False
    return stripped.lower().startswith(("http://", "https://"))


def _derive_manual_title(raw_text: str) -> str:
    """Derive a clean non-empty job title from the first non-empty line of raw JD text."""
    for line in raw_text.splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            if len(collapsed) <= _MAX_DERIVED_TITLE_CHARS:
                return collapsed
            return collapsed[: _MAX_DERIVED_TITLE_CHARS - 1].rstrip() + "…"
    return "Manual Job Submission"


def _derive_manual_location(raw_text: str, preferences: JobPreferences) -> str:
    """Deterministically extract a location hint from raw JD text if explicitly stated."""
    line_match = _LOCATION_LINE_RE.search(raw_text)
    if line_match:
        return " ".join(line_match.group(1).split())

    loc = preferences.locations
    candidates = [
        *loc.allowed_cities,
        *loc.allowed_countries,
        *loc.allowed_regions,
        *loc.remote_allowed_regions,
    ]
    for candidate in candidates:
        cleaned = candidate.strip()
        if not cleaned:
            continue
        if re.search(rf"(?i)\b{re.escape(cleaned)}\b", raw_text):
            return cleaned
    return ""


class SlackCopilotController:
    """Thread-safe, offline-testable controller for all Slack co-pilot interactions."""

    def __init__(
        self,
        *,
        config: SlackConfig,
        slack_client: SlackClient,
        repository: JobRepository,
        profile: MasterProfile,
        preferences: JobPreferences,
        llm_client: StructuredLLMClient,
        checkpoint_db_path: Path | str,
        drafts_dir: Path | str,
        compiler: DocumentCompiler | None = None,
        executor: ThreadPoolExecutor | None = None,
        http_client: httpx.Client | None = None,
        max_event_cache_size: int = 1000,
    ) -> None:
        self._config = config
        self._slack_client = slack_client
        self._repository = repository
        self._profile = profile
        self._preferences = preferences
        self._llm_client = llm_client
        self._checkpoint_db_path = Path(checkpoint_db_path)
        self._drafts_dir = Path(drafts_dir)
        self._compiler = compiler
        self._http_client = http_client

        self._owns_executor = executor is None
        self._executor = executor or ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="slack-copilot",
        )
        self._max_event_cache_size = max(1, max_event_cache_size)
        self._event_cache: OrderedDict[str, None] = OrderedDict()
        self._event_cache_lock = threading.Lock()
        self._thread_locks: dict[str, threading.Lock] = {}
        self._thread_locks_guard = threading.Lock()

    def close(self) -> None:
        """Shut down the internal background worker pool if owned by this controller."""
        if self._owns_executor:
            self._executor.shutdown(wait=True)

    def _is_authorized_user(self, user_id: str | None) -> bool:
        if not self._config.allowed_user_ids:
            return True
        return bool(user_id and user_id in self._config.allowed_user_ids)

    def _claim_event_id(self, event_id: str | None) -> bool:
        if not event_id:
            return True
        with self._event_cache_lock:
            if event_id in self._event_cache:
                return False
            self._event_cache[event_id] = None
            while len(self._event_cache) > self._max_event_cache_size:
                self._event_cache.popitem(last=False)
            return True

    def _evict_event_id(self, event_id: str | None) -> None:
        if not event_id:
            return
        with self._event_cache_lock:
            self._event_cache.pop(event_id, None)

    def _get_thread_lock(self, thread_ts: str) -> threading.Lock:
        with self._thread_locks_guard:
            lock = self._thread_locks.get(thread_ts)
            if lock is None:
                lock = threading.Lock()
                self._thread_locks[thread_ts] = lock
            return lock

    def _build_runner(
        self,
        *,
        status_callback: Callable[[str], None] | None = None,
    ) -> TailoringWorkflowRunner:
        return TailoringWorkflowRunner(
            repository=self._repository,
            profile=self._profile,
            llm_client=self._llm_client,
            checkpoint_db_path=self._checkpoint_db_path,
            drafts_dir=self._drafts_dir,
            compiler=self._compiler,
            layout_guardrails=self._preferences.layout_guardrails,
            status_callback=status_callback,
        )

    def _safe_ack(
        self,
        ack: Callable[[], None] | None,
        *,
        event_id: str | None,
        channel_id: str | None,
        user_id: str | None = None,
        thread_ts: str | None = None,
        ephemeral: bool = False,
    ) -> bool:
        if ack is None:
            return True
        try:
            ack()
            return True
        except Exception as exc:
            logger.exception(
                "Slack ack failed (event_id=%s, channel=%s, thread_ts=%s)",
                event_id,
                channel_id,
                thread_ts,
            )
            self._notify_error(
                channel_id=channel_id or self._config.drafts_channel_id,
                user_id=user_id,
                thread_ts=thread_ts,
                ephemeral=ephemeral,
                message=(
                    f"⚠️ Failed to acknowledge Slack request ({exc}). "
                    "Please retry your request."
                ),
            )
            return False

    def _notify_error(
        self,
        *,
        channel_id: str,
        message: str,
        user_id: str | None = None,
        thread_ts: str | None = None,
        ephemeral: bool = False,
    ) -> None:
        try:
            if ephemeral and user_id:
                self._slack_client.post_ephemeral(
                    channel=channel_id,
                    user=user_id,
                    text=message,
                    thread_ts=thread_ts,
                )
            else:
                self._slack_client.post_message(
                    channel=channel_id,
                    text=message,
                    thread_ts=thread_ts,
                )
        except Exception:
            logger.exception(
                "Failed to deliver Slack error notification (channel=%s, thread_ts=%s)",
                channel_id,
                thread_ts,
            )

    def handle_message_event(
        self,
        *,
        body: Mapping[str, Any],
        event: Mapping[str, Any],
        ack: Callable[[], None] | None = None,
    ) -> Future[None] | None:
        """Handle Slack message events with loop prevention, dedupe, and async execution."""
        event_id = str(body.get("event_id") or "").strip() or None
        channel = str(event.get("channel") or "").strip()
        thread_ts = str(event.get("thread_ts") or "").strip()
        message_ts = str(event.get("ts") or "").strip()
        user_id = str(event.get("user") or "").strip() or None

        if not self._safe_ack(
            ack,
            event_id=event_id,
            channel_id=channel or self._config.drafts_channel_id,
            user_id=user_id,
            thread_ts=thread_ts or None,
            ephemeral=False,
        ):
            return None

        # Loop prevention & authorization guards
        if event.get("bot_id"):
            return None
        if event.get("subtype") is not None:
            return None
        if channel != self._config.drafts_channel_id:
            return None
        if not thread_ts or (message_ts and thread_ts == message_ts):
            return None
        if not self._is_authorized_user(user_id):
            return None

        user_text = str(event.get("text") or "").strip()
        if not user_text:
            return None

        if not self._claim_event_id(event_id):
            logger.debug("Ignoring duplicate Slack event_id=%s", event_id)
            return None

        return self._executor.submit(
            self._process_thread_reply,
            event_id=event_id,
            thread_ts=thread_ts,
            user_text=user_text,
        )

    def _process_thread_reply(
        self,
        *,
        event_id: str | None,
        thread_ts: str,
        user_text: str,
    ) -> None:
        try:
            job = self._repository.get_job_by_slack_thread_ts(thread_ts)
        except Exception as exc:
            logger.exception(
                "Error looking up Slack thread job (event_id=%s, thread_ts=%s)",
                event_id,
                thread_ts,
            )
            self._evict_event_id(event_id)
            self._notify_error(
                channel_id=self._config.drafts_channel_id,
                thread_ts=thread_ts,
                message=(
                    f"⚠️ Sorry, something went wrong while looking up this thread ({exc}). "
                    "Please send your message again to retry."
                ),
            )
            return
        if job is None:
            return
        if job.status in _FINALIZED_STATUSES:
            self._slack_client.post_message(
                channel=self._config.drafts_channel_id,
                thread_ts=thread_ts,
                text=f"This job is already finalized as `{job.status.value}`.",
            )
            return

        lock = self._get_thread_lock(thread_ts)
        if not lock.acquire(blocking=False):
            self._slack_client.post_message(
                channel=self._config.drafts_channel_id,
                thread_ts=thread_ts,
                text=BUSY_THREAD_MESSAGE,
            )
            return

        try:
            langgraph_thread_id = job.langgraph_thread_id or f"job-{job.job_id}"
            reiterate_triggered = False

            def _status_callback(message: str) -> None:
                nonlocal reiterate_triggered
                if message == WORKSHOPPING_MESSAGE or message.strip():
                    reiterate_triggered = True
                    self._slack_client.post_message(
                        channel=self._config.drafts_channel_id,
                        thread_ts=thread_ts,
                        text=message,
                    )

            with self._build_runner(status_callback=_status_callback) as runner:
                result = runner.resume_review(langgraph_thread_id, user_text)

            payload = result.interrupt_payload or {}
            state = result.state or {}
            reply_text = str(
                payload.get("last_ideation_reply")
                or state.get("last_ideation_reply")
                or ""
            ).strip()
            warnings = [
                str(w).strip()
                for w in (
                    payload.get("remaining_warnings")
                    or state.get("remaining_warnings")
                    or []
                )
                if str(w).strip()
            ]

            if reiterate_triggered:
                cv_pdf_path = (
                    payload.get("cv_pdf_path")
                    or state.get("cv_pdf_path")
                    or job.cv_pdf_path
                )
                cover_letter_pdf_path = (
                    payload.get("cover_letter_pdf_path")
                    or state.get("cover_letter_pdf_path")
                    or job.cover_letter_pdf_path
                )
                if not cv_pdf_path or not cover_letter_pdf_path:
                    raise RuntimeError(
                        f"Re-iteration completed for job '{job.job_id}' without compiled PDF paths."
                    )

                cv_file_id = self._slack_client.upload_pdf(
                    channel=self._config.drafts_channel_id,
                    thread_ts=thread_ts,
                    file_path=str(cv_pdf_path),
                    title=f"{job.company or '-'} — {job.title} (CV - Revised)",
                )
                cover_letter_file_id = self._slack_client.upload_pdf(
                    channel=self._config.drafts_channel_id,
                    thread_ts=thread_ts,
                    file_path=str(cover_letter_pdf_path),
                    title=f"{job.company or '-'} — {job.title} (Cover Letter - Revised)",
                )
                self._repository.update_job(
                    job.job_id,
                    slack_cv_file_id=cv_file_id,
                    slack_cover_letter_file_id=cover_letter_file_id,
                )

                summary_lines: list[str] = []
                if reply_text:
                    summary_lines.append(reply_text)
                else:
                    summary_lines.append(
                        "Uploaded revised CV and Cover Letter PDFs above."
                    )
                for warning in warnings:
                    summary_lines.append(f"⚠️ {warning}")
                self._slack_client.post_message(
                    channel=self._config.drafts_channel_id,
                    thread_ts=thread_ts,
                    text="\n".join(summary_lines),
                )
            else:
                self._slack_client.post_message(
                    channel=self._config.drafts_channel_id,
                    thread_ts=thread_ts,
                    text=reply_text or "Got it — let me know if you want to revise the drafts.",
                )
        except Exception as exc:
            logger.exception(
                "Error processing Slack thread reply (event_id=%s, job_id=%s, thread_ts=%s)",
                event_id,
                job.job_id,
                thread_ts,
            )
            self._evict_event_id(event_id)
            self._notify_error(
                channel_id=self._config.drafts_channel_id,
                thread_ts=thread_ts,
                message=(
                    f"⚠️ Sorry, something went wrong while processing your message ({exc}). "
                    "Your thread is unlocked — please send your message again to retry."
                ),
            )
        finally:
            lock.release()

    def handle_finalize_action(
        self,
        *,
        action: Literal["approve", "dismiss"],
        body: Mapping[str, Any],
        ack: Callable[[], None],
    ) -> Future[None] | None:
        """Handle Block Kit Approve and Dismiss button clicks."""
        event_id = str(body.get("event_id") or "").strip() or None
        user_id = str((body.get("user") or {}).get("id") or "").strip() or None
        channel_id = (
            str((body.get("channel") or {}).get("id") or "").strip()
            or self._config.drafts_channel_id
        )
        parent_ts = str((body.get("message") or {}).get("ts") or "").strip() or None

        if not self._safe_ack(
            ack,
            event_id=event_id,
            channel_id=channel_id,
            user_id=user_id,
            thread_ts=parent_ts,
            ephemeral=True,
        ):
            return None

        if not self._is_authorized_user(user_id):
            return None

        actions = body.get("actions") or []
        job_id = ""
        if isinstance(actions, list) and actions and isinstance(actions[0], Mapping):
            job_id = str(actions[0].get("value") or "").strip()
        if not job_id:
            logger.error(
                "Slack %s action missing job_id value (event_id=%s, user_id=%s)",
                action,
                event_id,
                user_id,
            )
            return None

        if not self._claim_event_id(event_id):
            logger.debug("Ignoring duplicate Slack action event_id=%s", event_id)
            return None

        return self._executor.submit(
            self._process_finalize_action,
            action=action,
            event_id=event_id,
            job_id=job_id,
            channel_id=channel_id,
            user_id=user_id,
            parent_ts=parent_ts,
        )

    def _process_finalize_action(
        self,
        *,
        action: Literal["approve", "dismiss"],
        event_id: str | None,
        job_id: str,
        channel_id: str,
        user_id: str | None,
        parent_ts: str | None,
    ) -> None:
        try:
            job = self._repository.get_job(job_id)
        except Exception as exc:
            logger.exception(
                "Error looking up job for Slack %s action (event_id=%s, job_id=%s)",
                action,
                event_id,
                job_id,
            )
            self._evict_event_id(event_id)
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                thread_ts=parent_ts,
                ephemeral=not bool(parent_ts),
                message=(
                    f"⚠️ Failed to look up job `{job_id}` for {action} ({exc}). "
                    "Please click the button again to retry."
                ),
            )
            return
        if job is None:
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                thread_ts=parent_ts,
                ephemeral=True,
                message=f"⚠️ Could not find job `{job_id}` in the tracker.",
            )
            return

        if job.status in _FINALIZED_STATUSES:
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                thread_ts=job.slack_thread_ts or parent_ts,
                ephemeral=True,
                message=(
                    f"This job ({job.company or '-'} — {job.title}) is already finalized "
                    f"as `{job.status.value}`."
                ),
            )
            return

        thread_ts = job.slack_thread_ts or parent_ts or job.job_id
        lock = self._get_thread_lock(thread_ts)
        if not lock.acquire(blocking=False):
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                thread_ts=job.slack_thread_ts or parent_ts,
                ephemeral=True,
                message=BUSY_THREAD_MESSAGE,
            )
            return

        try:
            refreshed = self._repository.get_job(job_id)
            if refreshed is None:
                return
            if refreshed.status in _FINALIZED_STATUSES:
                self._notify_error(
                    channel_id=channel_id,
                    user_id=user_id,
                    thread_ts=refreshed.slack_thread_ts or parent_ts,
                    ephemeral=True,
                    message=(
                        f"This job ({refreshed.company or '-'} — {refreshed.title}) "
                        f"is already finalized as `{refreshed.status.value}`."
                    ),
                )
                return

            langgraph_thread_id = refreshed.langgraph_thread_id or f"job-{refreshed.job_id}"
            with self._build_runner() as runner:
                result = runner.resume_review(langgraph_thread_id, {"action": action})

            final_status = (
                ApplicationStatus.READY_TO_SUBMIT
                if action == "approve"
                else ApplicationStatus.REJECTED
            )
            finalized_job = self._repository.get_job(job_id) or refreshed
            card_kwargs = build_card_kwargs_from_job(finalized_job, result)
            finalized_blocks = build_finalized_job_blocks(
                final_status=final_status,
                **card_kwargs,
            )
            target_ts = finalized_job.slack_thread_ts or parent_ts
            fallback_text = (
                f"{card_kwargs['company']} — {card_kwargs['title']} ({final_status.value})"
            )
            if target_ts:
                self._slack_client.update_message(
                    channel=channel_id,
                    ts=target_ts,
                    text=fallback_text,
                    blocks=finalized_blocks,
                )
                confirmation = (
                    "✅ Approved! Status updated to `Ready_to_Submit`."
                    if final_status == ApplicationStatus.READY_TO_SUBMIT
                    else "❌ Dismissed. Status updated to `Rejected`."
                )
                self._slack_client.post_message(
                    channel=channel_id,
                    thread_ts=target_ts,
                    text=confirmation,
                )
        except Exception as exc:
            logger.exception(
                "Error finalizing job via Slack button "
                "(event_id=%s, job_id=%s, thread_ts=%s, action=%s)",
                event_id,
                job_id,
                thread_ts,
                action,
            )
            self._evict_event_id(event_id)
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                thread_ts=job.slack_thread_ts or parent_ts,
                ephemeral=not bool(job.slack_thread_ts or parent_ts),
                message=(
                    f"⚠️ Failed to {action} job `{job_id}` ({exc}). "
                    "Please click the button again to retry."
                ),
            )
        finally:
            lock.release()

    def handle_add_job_command(
        self,
        *,
        command: Mapping[str, Any],
        ack: Callable[[], None],
    ) -> Future[None] | None:
        """Handle deterministic /add-job <url-or-text> slash command."""
        user_id = str(command.get("user_id") or "").strip() or None
        channel_id = (
            str(command.get("channel_id") or "").strip()
            or self._config.drafts_channel_id
        )
        raw_text = str(command.get("text") or "").strip()

        if not self._safe_ack(
            ack,
            event_id=None,
            channel_id=channel_id,
            user_id=user_id,
            ephemeral=True,
        ):
            return None

        if not self._is_authorized_user(user_id):
            return None

        if not raw_text:
            if user_id:
                self._slack_client.post_ephemeral(
                    channel=channel_id,
                    user=user_id,
                    text=(
                        "⚠️ Please provide a job URL or paste raw job description text. "
                        "Example: `/add-job https://example.com/jobs/junior-engineer`"
                    ),
                )
            return None

        if user_id:
            self._slack_client.post_ephemeral(
                channel=channel_id,
                user=user_id,
                text=ADDING_JOB_MESSAGE,
            )

        return self._executor.submit(
            self._process_add_job,
            channel_id=channel_id,
            user_id=user_id,
            raw_text=raw_text,
        )

    def _process_add_job(
        self,
        *,
        channel_id: str,
        user_id: str | None,
        raw_text: str,
    ) -> None:
        def _reply_ephemeral(text: str) -> None:
            if user_id:
                self._slack_client.post_ephemeral(
                    channel=channel_id,
                    user=user_id,
                    text=text,
                )
            else:
                self._slack_client.post_message(channel=channel_id, text=text)

        try:
            try:
                if _is_url_input(raw_text):
                    posting, prefilter, already_existed = submit_manual_job(
                        self._preferences,
                        self._repository,
                        url=raw_text,
                        client=self._http_client,
                    )
                else:
                    derived_title = _derive_manual_title(raw_text)
                    derived_location = _derive_manual_location(raw_text, self._preferences)
                    posting, prefilter, already_existed = submit_manual_job(
                        self._preferences,
                        self._repository,
                        text=raw_text,
                        title=derived_title,
                        location=derived_location,
                    )
            except ManualDropError as exc:
                hint = exc.hint or "Please paste the raw job description text instead."
                _reply_ephemeral(f"❌ Could not add job: {exc.reason}. {hint}")
                return

            if already_existed:
                existing = self._repository.get_job(posting.job_id)
                status_label = existing.status.value if existing is not None else "existing"
                _reply_ephemeral(
                    f"Job `{posting.job_id}` ({posting.company or '-'} — {posting.title}) "
                    f"already exists in the tracker with status `{status_label}`."
                )
                return

            if prefilter is not None and not prefilter.passed:
                _reply_ephemeral(
                    f"Dropped (`PreFiltered_Out`): {prefilter.reason}"
                )
                return

            decision = score_single_job(
                posting,
                self._profile,
                self._preferences,
                self._llm_client,
            )
            self._repository.update_job(
                posting.job_id,
                status=decision.status,
                rejection_reason=decision.rejection_reason,
                fit_score=decision.fit_score,
                fit_breakdown_json=decision.to_breakdown_json(),
            )

            if decision.status == ApplicationStatus.SCORED_OUT or not decision.passed:
                reason = decision.rejection_reason or "Did not meet fit threshold."
                _reply_ephemeral(
                    f"Dropped (`Scored_Out`) — {posting.company or '-'} — {posting.title}\n"
                    f"• Fit score: {decision.fit_score:.2f}/10 "
                    f"({decision.effective_tier} threshold: {decision.tier_threshold * 10:.1f}/10)\n"
                    f"• Reason: {reason}"
                )
                return

            with self._build_runner() as runner:
                draft_result = runner.draft_job(posting.job_id)

            stored_job = self._repository.get_job(posting.job_id)
            if stored_job is None:
                raise RuntimeError(
                    f"Drafted job '{posting.job_id}' disappeared from repository."
                )

            publish_draft_to_slack(
                job=stored_job,
                slack_client=self._slack_client,
                repository=self._repository,
                config=self._config,
                result=draft_result,
            )
            _reply_ephemeral(
                f"✅ Drafted and posted {stored_job.company or '-'} — {stored_job.title} "
                f"(fit {decision.fit_score:.1f}/10) to <#{self._config.drafts_channel_id}>."
            )
        except Exception as exc:
            logger.exception(
                "Error processing /add-job command (user_id=%s, channel=%s)",
                user_id,
                channel_id,
            )
            self._notify_error(
                channel_id=channel_id,
                user_id=user_id,
                ephemeral=True,
                message=(
                    f"⚠️ Failed to process `/add-job` ({exc}). "
                    "Please check the input and try again."
                ),
            )


def register_slack_handlers(bolt_app: App, controller: SlackCopilotController) -> None:
    """Register all #job-drafts message, button action, and /add-job handlers on a Bolt App."""

    @bolt_app.event("message")
    def _on_message(body: dict[str, Any], event: dict[str, Any]) -> None:
        controller.handle_message_event(body=body, event=event)

    @bolt_app.action(APPROVE_ACTION_ID)
    def _on_approve(ack: Callable[[], None], body: dict[str, Any]) -> None:
        controller.handle_finalize_action(action="approve", body=body, ack=ack)

    @bolt_app.action(DISMISS_ACTION_ID)
    def _on_dismiss(ack: Callable[[], None], body: dict[str, Any]) -> None:
        controller.handle_finalize_action(action="dismiss", body=body, ack=ack)

    @bolt_app.command(ADD_JOB_COMMAND)
    def _on_add_job(ack: Callable[[], None], command: dict[str, Any]) -> None:
        controller.handle_add_job_command(command=command, ack=ack)
