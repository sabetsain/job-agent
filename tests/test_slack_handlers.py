"""Offline unit and integration tests for Slack publisher, HITL handlers, /add-job, and transport app."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from job_agent.auditing import AuditResult
from job_agent.graph import (
    DraftDocuments,
    IdeationResponse,
    ProfileSuggestionDraft,
    TailoringWorkflowRunner,
    ThreadIntentDecision,
)
from job_agent.graph.nodes import WORKSHOPPING_MESSAGE
from job_agent.llm.client import ModelTier
from job_agent.rendering.compiler import DocumentCompiler
from job_agent.schemas.jobs import ApplicationStatus
from job_agent.schemas.preferences import JobPreferences, load_job_preferences
from job_agent.scoring.models import ScoringEvidence
from job_agent.slack import (
    ADDING_JOB_MESSAGE,
    APPROVE_ACTION_ID,
    APPROVED_BADGE_TEXT,
    BUSY_THREAD_MESSAGE,
    DISMISS_ACTION_ID,
    DISMISSED_BADGE_TEXT,
    SlackConfig,
    SlackCopilotController,
    SlackSecrets,
    create_http_app,
    publish_draft_to_slack,
    publish_unposted_review_jobs,
    run_socket_mode,
)
from job_agent.storage.repository import JobRepository
from tests.test_tailoring_graph import (
    _clean_en_cover_letter,
    _clean_en_cv,
    _sample_plan,
    _sample_profile,
    _seed_queued_job,
)

T = TypeVar("T", bound=BaseModel)


class FakeSlackClient:
    """Thread-safe in-memory SlackClient fake recording all messages, updates, and PDF uploads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._msg_seq = 0
        self._file_seq = 0
        self.posted_messages: list[dict[str, Any]] = []
        self.updated_messages: list[dict[str, Any]] = []
        self.ephemeral_messages: list[dict[str, Any]] = []
        self.uploaded_pdfs: list[dict[str, Any]] = []
        self.fail_next_upload: Exception | None = None

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> str:
        with self._lock:
            self._msg_seq += 1
            ts = f"1700000000.{self._msg_seq:06d}"
            self.posted_messages.append(
                {
                    "channel": channel,
                    "text": text,
                    "blocks": blocks,
                    "thread_ts": thread_ts,
                    "ts": ts,
                }
            )
            return ts

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            self.updated_messages.append(
                {"channel": channel, "ts": ts, "text": text, "blocks": blocks}
            )

    def post_ephemeral(
        self,
        *,
        channel: str,
        user: str,
        text: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            self.ephemeral_messages.append(
                {
                    "channel": channel,
                    "user": user,
                    "text": text,
                    "thread_ts": thread_ts,
                    "blocks": blocks,
                }
            )

    def upload_pdf(
        self,
        *,
        channel: str,
        thread_ts: str,
        file_path: Path | str,
        title: str,
        initial_comment: str | None = None,
    ) -> str:
        path = Path(file_path)
        assert path.is_file(), f"Expected compiled PDF to exist on disk: {path}"
        with self._lock:
            if self.fail_next_upload is not None:
                exc = self.fail_next_upload
                self.fail_next_upload = None
                raise exc
            self._file_seq += 1
            file_id = f"F_PDF_{self._file_seq:03d}"
            self.uploaded_pdfs.append(
                {
                    "channel": channel,
                    "thread_ts": thread_ts,
                    "file_path": str(path),
                    "title": title,
                    "initial_comment": initial_comment,
                    "file_id": file_id,
                }
            )
            return file_id


class ScriptedLLMClient:
    """Deterministic scripted StructuredLLMClient supporting call hooks and failure injection."""

    def __init__(
        self,
        responses: list[BaseModel | Exception | Callable[[], BaseModel]],
    ) -> None:
        self._responses = list(responses)
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def invoke_structured(
        self,
        tier: ModelTier,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T:
        with self._lock:
            self.calls.append({"tier": tier, "schema": schema.__name__})
            if not self._responses:
                raise AssertionError(
                    f"Unexpected LLM call for {schema.__name__} (tier={tier})"
                )
            next_item = self._responses.pop(0)

        if callable(next_item) and not isinstance(next_item, BaseModel):
            next_item = next_item()
        if isinstance(next_item, Exception):
            raise next_item
        assert isinstance(next_item, schema), (
            f"Scripted response {type(next_item).__name__} does not match {schema.__name__}"
        )
        return next_item


def _slack_config() -> SlackConfig:
    return SlackConfig(
        mode="socket_mode",
        drafts_channel_id="C_DRAFTS",
        allowed_user_ids=["U_OWNER"],
    )


def _sample_preferences() -> JobPreferences:
    return load_job_preferences(Path("config/target_roles.example.yaml"))


def _passing_draft_responses() -> list[BaseModel]:
    plan = _sample_plan()
    plan.job_summary = (
        "Nordic Cloud Systems is hiring a Junior Backend Engineer in Copenhagen to build "
        "Python ingestion services and typed APIs."
    )
    return [
        plan,
        DraftDocuments(
            cv=_clean_en_cv(),
            cover_letter=_clean_en_cover_letter(),
            major_gaps=["Go production experience"],
        ),
        AuditResult(passed=True, violations=[]),
    ]


def _passing_scoring_evidence() -> ScoringEvidence:
    return ScoringEvidence(
        is_technical=True,
        seniority_tier="entry_level",
        inferred_min_years=0,
        seniority_signals=["Junior", "entry-level"],
        must_have_skills=["Python", "SQL", "Docker"],
        direct_matches=["Python", "SQL", "Docker"],
        transferable_matches=[],
        missing_must_haves=[],
        major_gaps=[],
        role_seniority_score=9.0,
        must_have_skills_score=9.0,
        domain_fit_score=8.5,
        nice_to_have_score=8.0,
        rationale="Strong entry-level Python backend match.",
    )


def _scored_out_evidence() -> ScoringEvidence:
    return ScoringEvidence(
        is_technical=True,
        seniority_tier="stretch",
        inferred_min_years=2,
        seniority_signals=["2+ years required"],
        must_have_skills=["Rust", "Kubernetes", "C++", "eBPF"],
        direct_matches=[],
        transferable_matches=[],
        missing_must_haves=["Rust", "Kubernetes", "C++", "eBPF"],
        major_gaps=["Rust", "eBPF"],
        role_seniority_score=5.0,
        must_have_skills_score=2.0,
        domain_fit_score=4.0,
        nice_to_have_score=3.0,
        rationale="Low core systems stack overlap.",
    )


def _build_drafted_job_and_controller(
    tmp_path: Path,
    extra_llm_responses: list[BaseModel | Exception | Callable[[], BaseModel]],
    *,
    http_client: httpx.Client | None = None,
) -> tuple[
    JobRepository,
    FakeSlackClient,
    ScriptedLLMClient,
    SlackCopilotController,
    str,
    str,
]:
    repo = JobRepository(tmp_path / "jobs.db")
    job_id = _seed_queued_job(repo, job_id="job-slack-1")
    llm = ScriptedLLMClient([*_passing_draft_responses(), *extra_llm_responses])
    slack = FakeSlackClient()
    config = _slack_config()
    profile = _sample_profile()
    prefs = _sample_preferences()
    checkpoint_db = tmp_path / "checkpoints.db"
    drafts_dir = tmp_path / "drafts"
    compiler = DocumentCompiler()

    with TailoringWorkflowRunner(
        repository=repo,
        profile=profile,
        llm_client=llm,
        checkpoint_db_path=checkpoint_db,
        drafts_dir=drafts_dir,
        compiler=compiler,
        layout_guardrails=prefs.layout_guardrails,
    ) as runner:
        draft_result = runner.draft_job(job_id)

    stored_job = repo.get_job(job_id)
    assert stored_job is not None
    published = publish_draft_to_slack(
        job=stored_job,
        slack_client=slack,
        repository=repo,
        config=config,
        result=draft_result,
    )
    controller = SlackCopilotController(
        config=config,
        slack_client=slack,
        repository=repo,
        profile=profile,
        preferences=prefs,
        llm_client=llm,
        checkpoint_db_path=checkpoint_db,
        drafts_dir=drafts_dir,
        compiler=compiler,
        http_client=http_client,
    )
    return repo, slack, llm, controller, job_id, published.thread_ts


def test_publish_draft_to_slack_posts_card_uploads_pdfs_and_recovers_after_crash(
    tmp_path: Path,
) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    job_id = _seed_queued_job(repo, job_id="job-pub-1")
    llm = ScriptedLLMClient(_passing_draft_responses())
    slack = FakeSlackClient()
    config = _slack_config()
    checkpoint_db = tmp_path / "checkpoints.db"
    drafts_dir = tmp_path / "drafts"

    with TailoringWorkflowRunner(
        repository=repo,
        profile=_sample_profile(),
        llm_client=llm,
        checkpoint_db_path=checkpoint_db,
        drafts_dir=drafts_dir,
        compiler=DocumentCompiler(),
    ) as runner:
        draft_result = runner.draft_job(job_id)
        stored_job = repo.get_job(job_id)
        assert stored_job is not None

        # Simulate mid-publish upload failure -> slack_thread_ts must remain None
        slack.fail_next_upload = RuntimeError("transient upload failure")
        with pytest.raises(RuntimeError, match="transient upload failure"):
            publish_draft_to_slack(
                job=stored_job,
                slack_client=slack,
                repository=repo,
                config=config,
                result=draft_result,
            )
        after_fail = repo.get_job(job_id)
        assert after_fail is not None
        assert after_fail.slack_thread_ts is None
        assert after_fail.slack_cv_file_id is None
        assert len(repo.list_unposted_review_jobs()) == 1

        # Recovery pass picks up the unposted Pending_Review job and persists all IDs
        published = publish_unposted_review_jobs(
            repository=repo,
            slack_client=slack,
            config=config,
            runner=runner,
        )

    assert len(published) == 1
    persisted = repo.get_job(job_id)
    assert persisted is not None
    assert persisted.slack_thread_ts == published[0].thread_ts
    assert persisted.slack_cv_file_id == published[0].cv_file_id
    assert persisted.slack_cover_letter_file_id == published[0].cover_letter_file_id
    assert len(slack.uploaded_pdfs) == 2
    assert all(item["thread_ts"] == published[0].thread_ts for item in slack.uploaded_pdfs)
    assert repo.list_unposted_review_jobs() == []


@pytest.mark.parametrize(
    "event_override",
    [
        {"bot_id": "B_SELF"},
        {"subtype": "file_share"},
        {"channel": "C_OTHER"},
        {"thread_ts": None},
        {"user": "U_INTRUDER"},
    ],
)
def test_loop_prevention_ignores_bot_subtype_wrong_channel_non_thread_and_unauthorized_user(
    tmp_path: Path,
    event_override: dict[str, Any],
) -> None:
    _repo, slack, llm, controller, _, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[],
    )
    try:
        initial_calls = len(llm.calls)
        initial_posts = len(slack.posted_messages)

        event: dict[str, Any] = {
            "channel": "C_DRAFTS",
            "thread_ts": thread_ts,
            "ts": "1700000999.000001",
            "user": "U_OWNER",
            "text": "Should we emphasize Pulumi?",
        }
        event.update(event_override)
        if event["thread_ts"] is None:
            event.pop("thread_ts")

        future = controller.handle_message_event(
            body={"event_id": "Ev_LOOP_1"},
            event=event,
        )
        assert future is None
        assert len(llm.calls) == initial_calls
        assert len(slack.posted_messages) == initial_posts
    finally:
        controller.close()


def test_thread_reply_chat_posts_ideation_without_pdf_upload_and_records_profile_suggestion(
    tmp_path: Path,
) -> None:
    repo, slack, _, controller, job_id, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[
            ThreadIntentDecision(intent="CHAT", rationale="User is brainstorming."),
            IdeationResponse(
                reply="Yes, let's highlight your Pulumi work as transferable to Terraform.",
                captured_ideation_note="Highlight Pulumi transferability.",
                new_session_verified_facts=["Used Pulumi in production at LEGO Group."],
                detected_profile_suggestions=[
                    ProfileSuggestionDraft(
                        kind="addition",
                        fact_text="Built Terraform-adjacent Pulumi stacks for 3 services.",
                        category="infrastructure",
                    )
                ],
            ),
        ],
    )
    try:
        uploads_before = len(slack.uploaded_pdfs)
        future = controller.handle_message_event(
            body={"event_id": "Ev_CHAT_1"},
            event={
                "channel": "C_DRAFTS",
                "thread_ts": thread_ts,
                "ts": "1700000100.000001",
                "user": "U_OWNER",
                "text": "Should we mention my Pulumi stacks here?",
            },
        )
        assert future is not None
        future.result(timeout=15)

        assert len(slack.uploaded_pdfs) == uploads_before
        assert slack.posted_messages[-1]["thread_ts"] == thread_ts
        assert "Pulumi" in slack.posted_messages[-1]["text"]

        suggestions = [
            s for s in repo.list_unconsumed_profile_suggestions() if s.job_id == job_id
        ]
        assert len(suggestions) == 1
        assert "Pulumi stacks" in suggestions[0].fact_text
    finally:
        controller.close()


def test_thread_reply_reiterate_posts_workshopping_uploads_revised_pdfs_and_updates_file_ids(
    tmp_path: Path,
) -> None:
    repo, slack, _, controller, job_id, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[
            ThreadIntentDecision(intent="REITERATE", rationale="Explicit rewrite request."),
            IdeationResponse(
                reply="Updated the CV and cover letter to foreground your Pulumi infrastructure work.",
                captured_ideation_note="Foreground Pulumi infrastructure work.",
            ),
            *_passing_draft_responses(),
        ],
    )
    try:
        before_job = repo.get_job(job_id)
        assert before_job is not None
        old_cv_id = before_job.slack_cv_file_id
        old_cl_id = before_job.slack_cover_letter_file_id
        uploads_before = len(slack.uploaded_pdfs)

        future = controller.handle_message_event(
            body={"event_id": "Ev_REITERATE_1"},
            event={
                "channel": "C_DRAFTS",
                "thread_ts": thread_ts,
                "ts": "1700000200.000001",
                "user": "U_OWNER",
                "text": "Please rewrite and regenerate the PDFs with Pulumi highlighted.",
            },
        )
        assert future is not None
        future.result(timeout=30)

        thread_texts = [
            msg["text"]
            for msg in slack.posted_messages
            if msg["thread_ts"] == thread_ts
        ]
        assert WORKSHOPPING_MESSAGE in thread_texts
        assert len(slack.uploaded_pdfs) == uploads_before + 2

        after_job = repo.get_job(job_id)
        assert after_job is not None
        assert after_job.slack_cv_file_id != old_cv_id
        assert after_job.slack_cover_letter_file_id != old_cl_id
        assert after_job.slack_cv_file_id == slack.uploaded_pdfs[-2]["file_id"]
        assert after_job.slack_cover_letter_file_id == slack.uploaded_pdfs[-1]["file_id"]
    finally:
        controller.close()


def test_approve_and_dismiss_buttons_finalize_update_parent_card_and_dedupe_clicks(
    tmp_path: Path,
) -> None:
    # 1. Approve flow + duplicate click no-op
    repo, slack, llm, controller, job_id, thread_ts = _build_drafted_job_and_controller(
        tmp_path / "approve",
        extra_llm_responses=[],
    )
    try:
        before = repo.get_job(job_id)
        assert before is not None
        acks: list[str] = []
        future = controller.handle_finalize_action(
            action="approve",
            body={
                "event_id": "Ev_APPROVE_1",
                "user": {"id": "U_OWNER"},
                "channel": {"id": "C_DRAFTS"},
                "message": {"ts": thread_ts},
                "actions": [{"action_id": APPROVE_ACTION_ID, "value": job_id}],
            },
            ack=lambda: acks.append("ok"),
        )
        assert acks == ["ok"]
        assert future is not None
        future.result(timeout=15)

        approved = repo.get_job(job_id)
        assert approved is not None
        assert approved.status == ApplicationStatus.READY_TO_SUBMIT
        assert approved.slack_cv_file_id == before.slack_cv_file_id
        assert approved.slack_cover_letter_file_id == before.slack_cover_letter_file_id
        assert len(slack.updated_messages) == 1
        updated_blocks = slack.updated_messages[0]["blocks"]
        rendered = str(updated_blocks)
        assert APPROVED_BADGE_TEXT in rendered
        assert "Apply ↗" in rendered
        assert APPROVE_ACTION_ID not in rendered
        assert DISMISS_ACTION_ID not in rendered

        # Duplicate click -> safe no-op with ephemeral notice and 0 new LLM calls
        calls_before = len(llm.calls)
        dup_future = controller.handle_finalize_action(
            action="approve",
            body={
                "event_id": "Ev_APPROVE_2",
                "user": {"id": "U_OWNER"},
                "channel": {"id": "C_DRAFTS"},
                "message": {"ts": thread_ts},
                "actions": [{"action_id": APPROVE_ACTION_ID, "value": job_id}],
            },
            ack=lambda: acks.append("ok2"),
        )
        assert dup_future is not None
        dup_future.result(timeout=15)
        assert len(llm.calls) == calls_before
        assert any("already finalized" in msg["text"] for msg in slack.ephemeral_messages)
    finally:
        controller.close()

    # 2. Dismiss flow
    repo2, slack2, _, controller2, job_id2, thread_ts2 = _build_drafted_job_and_controller(
        tmp_path / "dismiss",
        extra_llm_responses=[],
    )
    try:
        future2 = controller2.handle_finalize_action(
            action="dismiss",
            body={
                "event_id": "Ev_DISMISS_1",
                "user": {"id": "U_OWNER"},
                "channel": {"id": "C_DRAFTS"},
                "message": {"ts": thread_ts2},
                "actions": [{"action_id": DISMISS_ACTION_ID, "value": job_id2}],
            },
            ack=lambda: None,
        )
        assert future2 is not None
        future2.result(timeout=15)

        dismissed = repo2.get_job(job_id2)
        assert dismissed is not None
        assert dismissed.status == ApplicationStatus.REJECTED
        assert DISMISSED_BADGE_TEXT in str(slack2.updated_messages[0]["blocks"])
        assert "Apply ↗" in str(slack2.updated_messages[0]["blocks"])
    finally:
        controller2.close()


def test_concurrent_thread_replies_enforce_per_thread_lock_with_wait_message(
    tmp_path: Path,
) -> None:
    entered_turn_1 = threading.Event()
    release_turn_1 = threading.Event()

    def _blocking_intent() -> ThreadIntentDecision:
        entered_turn_1.set()
        release_turn_1.wait(timeout=10)
        return ThreadIntentDecision(intent="CHAT", rationale="Slow turn 1.")

    _, slack, _, controller, _, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[
            _blocking_intent,
            IdeationResponse(reply="Turn 1 complete."),
        ],
    )
    try:
        f1 = controller.handle_message_event(
            body={"event_id": "Ev_CONC_1"},
            event={
                "channel": "C_DRAFTS",
                "thread_ts": thread_ts,
                "ts": "1700000300.000001",
                "user": "U_OWNER",
                "text": "First question",
            },
        )
        assert f1 is not None
        assert entered_turn_1.wait(timeout=5)

        f2 = controller.handle_message_event(
            body={"event_id": "Ev_CONC_2"},
            event={
                "channel": "C_DRAFTS",
                "thread_ts": thread_ts,
                "ts": "1700000300.000002",
                "user": "U_OWNER",
                "text": "Second question right away",
            },
        )
        assert f2 is not None
        f2.result(timeout=5)
        assert any(
            msg["text"] == BUSY_THREAD_MESSAGE and msg["thread_ts"] == thread_ts
            for msg in slack.posted_messages
        )

        release_turn_1.set()
        f1.result(timeout=15)
        assert any(msg["text"] == "Turn 1 complete." for msg in slack.posted_messages)
    finally:
        release_turn_1.set()
        controller.close()


def test_event_id_dedupe_absorbs_retries_and_evicts_on_worker_failure_for_clean_retry(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, slack, llm, controller, _, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[
            RuntimeError("upstream LLM timeout"),
            ThreadIntentDecision(intent="CHAT", rationale="Clean retry after failure."),
            IdeationResponse(reply="Recovered cleanly on retry."),
        ],
    )
    try:
        event = {
            "channel": "C_DRAFTS",
            "thread_ts": thread_ts,
            "ts": "1700000400.000001",
            "user": "U_OWNER",
            "text": "How strong is my fit?",
        }
        with caplog.at_level(logging.ERROR):
            f_fail = controller.handle_message_event(
                body={"event_id": "Ev_RETRY_ME"},
                event=event,
            )
            assert f_fail is not None
            f_fail.result(timeout=15)

        assert any("Ev_RETRY_ME" in rec.message for rec in caplog.records)
        assert any(
            "upstream LLM timeout" in msg["text"] and msg["thread_ts"] == thread_ts
            for msg in slack.posted_messages
        )

        # Because Ev_RETRY_ME was evicted on failure and the thread lock was released,
        # re-delivering the exact same event_id succeeds cleanly.
        f_retry = controller.handle_message_event(
            body={"event_id": "Ev_RETRY_ME"},
            event=event,
        )
        assert f_retry is not None
        f_retry.result(timeout=15)
        assert any(
            msg["text"] == "Recovered cleanly on retry." for msg in slack.posted_messages
        )

        # A third delivery of the now-succeeded event_id is absorbed as a duplicate.
        calls_before = len(llm.calls)
        f_dup = controller.handle_message_event(
            body={"event_id": "Ev_RETRY_ME"},
            event=event,
        )
        assert f_dup is None
        assert len(llm.calls) == calls_before
    finally:
        controller.close()


def test_add_job_blank_and_blocked_url_fail_loudly_without_db_rows(
    tmp_path: Path,
) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    slack = FakeSlackClient()
    llm = ScriptedLLMClient([])

    def _blocked_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=403, text="Forbidden - Login required")

    http_client = httpx.Client(transport=httpx.MockTransport(_blocked_transport))
    controller = SlackCopilotController(
        config=_slack_config(),
        slack_client=slack,
        repository=repo,
        profile=_sample_profile(),
        preferences=_sample_preferences(),
        llm_client=llm,
        checkpoint_db_path=tmp_path / "checkpoints.db",
        drafts_dir=tmp_path / "drafts",
        compiler=DocumentCompiler(),
        http_client=http_client,
    )
    try:
        # 1. Blank input
        acks: list[str] = []
        f_blank = controller.handle_add_job_command(
            command={"user_id": "U_OWNER", "channel_id": "C_DRAFTS", "text": "   "},
            ack=lambda: acks.append("blank"),
        )
        assert f_blank is None
        assert acks == ["blank"]
        assert repo.list_jobs() == []
        assert any("provide a job URL" in m["text"] for m in slack.ephemeral_messages)

        # 2. Blocked / auth-gated URL
        f_blocked = controller.handle_add_job_command(
            command={
                "user_id": "U_OWNER",
                "channel_id": "C_DRAFTS",
                "text": "https://blocked.example.com/jobs/123",
            },
            ack=lambda: acks.append("blocked"),
        )
        assert f_blocked is not None
        f_blocked.result(timeout=15)
        assert acks == ["blank", "blocked"]
        assert any(m["text"] == ADDING_JOB_MESSAGE for m in slack.ephemeral_messages)
        assert any("Could not add job" in m["text"] for m in slack.ephemeral_messages)
        assert repo.list_jobs() == []
        assert llm.calls == []
    finally:
        http_client.close()
        controller.close()


def test_add_job_prefiltered_out_and_scored_out_drop_and_explain_without_drafting(
    tmp_path: Path,
) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    slack = FakeSlackClient()
    llm = ScriptedLLMClient([_scored_out_evidence()])
    controller = SlackCopilotController(
        config=_slack_config(),
        slack_client=slack,
        repository=repo,
        profile=_sample_profile(),
        preferences=_sample_preferences(),
        llm_client=llm,
        checkpoint_db_path=tmp_path / "checkpoints.db",
        drafts_dir=tmp_path / "drafts",
        compiler=DocumentCompiler(),
    )
    try:
        # 1. PreFiltered_Out (Senior role)
        f_pre = controller.handle_add_job_command(
            command={
                "user_id": "U_OWNER",
                "channel_id": "C_DRAFTS",
                "text": "Senior Staff Backend Engineer\nRequires 8+ years of distributed systems experience in Copenhagen.",
            },
            ack=lambda: None,
        )
        assert f_pre is not None
        f_pre.result(timeout=15)
        assert any("PreFiltered_Out" in m["text"] for m in slack.ephemeral_messages)
        assert slack.posted_messages == []

        # 2. Scored_Out (passes prefilter, fails Stage 1 scoring)
        f_scored = controller.handle_add_job_command(
            command={
                "user_id": "U_OWNER",
                "channel_id": "C_DRAFTS",
                "text": "Junior Kernel Engineer\nWork on Rust and eBPF kernel modules in Copenhagen.",
            },
            ack=lambda: None,
        )
        assert f_scored is not None
        f_scored.result(timeout=15)
        scored_notices = [
            m["text"] for m in slack.ephemeral_messages if "Scored_Out" in m["text"]
        ]
        assert len(scored_notices) == 1
        assert "Fit score:" in scored_notices[0]
        assert slack.posted_messages == []
        assert slack.uploaded_pdfs == []
    finally:
        controller.close()


def test_add_job_passing_raw_text_derives_title_drafts_and_publishes_thread(
    tmp_path: Path,
) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    slack = FakeSlackClient()
    llm = ScriptedLLMClient([_passing_scoring_evidence(), *_passing_draft_responses()])
    controller = SlackCopilotController(
        config=_slack_config(),
        slack_client=slack,
        repository=repo,
        profile=_sample_profile(),
        preferences=_sample_preferences(),
        llm_client=llm,
        checkpoint_db_path=tmp_path / "checkpoints.db",
        drafts_dir=tmp_path / "drafts",
        compiler=DocumentCompiler(),
    )
    try:
        f_pass = controller.handle_add_job_command(
            command={
                "user_id": "U_OWNER",
                "channel_id": "C_DRAFTS",
                "text": (
                    "Junior Backend Engineer\n"
                    "Build Python, SQL, and Docker backend services in Copenhagen, Denmark."
                ),
            },
            ack=lambda: None,
        )
        assert f_pass is not None
        f_pass.result(timeout=30)

        jobs = repo.list_jobs()
        assert len(jobs) == 1
        job = jobs[0]
        assert job.title == "Junior Backend Engineer"
        assert job.status == ApplicationStatus.PENDING_REVIEW
        assert job.slack_thread_ts is not None
        assert job.slack_cv_file_id is not None
        assert job.slack_cover_letter_file_id is not None
        assert len(slack.posted_messages) == 1
        assert len(slack.uploaded_pdfs) == 2
    finally:
        controller.close()


def test_create_http_app_healthz_and_slack_routes_registered(tmp_path: Path) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    controller = SlackCopilotController(
        config=SlackConfig(mode="http", drafts_channel_id="C_DRAFTS"),
        slack_client=FakeSlackClient(),
        repository=repo,
        profile=_sample_profile(),
        preferences=_sample_preferences(),
        llm_client=ScriptedLLMClient([]),
        checkpoint_db_path=tmp_path / "checkpoints.db",
        drafts_dir=tmp_path / "drafts",
    )
    try:
        http_app = create_http_app(
            config=SlackConfig(mode="http", drafts_channel_id="C_DRAFTS"),
            controller=controller,
            secrets=SlackSecrets(
                bot_token="xoxb-test-token",
                signing_secret="test-signing-secret",
            ),
        )
        client = TestClient(http_app)
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

        route_paths = {getattr(route, "path", "") for route in http_app.routes}
        assert "/slack/events" in route_paths
        assert "/slack/interactions" in route_paths
        assert "/slack/commands" in route_paths
    finally:
        controller.close()


def test_run_socket_mode_validates_auth_test_and_starts_handler(tmp_path: Path) -> None:
    repo = JobRepository(tmp_path / "jobs.db")
    controller = SlackCopilotController(
        config=_slack_config(),
        slack_client=FakeSlackClient(),
        repository=repo,
        profile=_sample_profile(),
        preferences=_sample_preferences(),
        llm_client=ScriptedLLMClient([]),
        checkpoint_db_path=tmp_path / "checkpoints.db",
        drafts_dir=tmp_path / "drafts",
    )
    started: list[tuple[Any, str]] = []

    class _FakeSocketModeHandler:
        def __init__(self, app: Any, app_token: str) -> None:
            self.app = app
            self.app_token = app_token

        def start(self) -> None:
            started.append((self.app, self.app_token))

    class _FakeAdapter:
        def __init__(self, should_fail: bool = False) -> None:
            self.should_fail = should_fail
            self.auth_called = False

        def auth_test(self) -> dict[str, Any]:
            self.auth_called = True
            if self.should_fail:
                raise RuntimeError("invalid_auth")
            return {"ok": True, "user_id": "U_BOT"}

    secrets = SlackSecrets(bot_token="xoxb-test", app_token="xapp-test")
    try:
        bad_adapter = _FakeAdapter(should_fail=True)
        with pytest.raises(RuntimeError, match="invalid_auth"):
            run_socket_mode(
                config=_slack_config(),
                controller=controller,
                secrets=secrets,
                slack_adapter=bad_adapter,  # type: ignore[arg-type]
                handler_factory=_FakeSocketModeHandler,  # type: ignore[arg-type]
            )
        assert bad_adapter.auth_called

        good_adapter = _FakeAdapter(should_fail=False)
        run_socket_mode(
            config=_slack_config(),
            controller=controller,
            secrets=secrets,
            slack_adapter=good_adapter,  # type: ignore[arg-type]
            handler_factory=_FakeSocketModeHandler,  # type: ignore[arg-type]
        )
        assert good_adapter.auth_called
        assert len(started) == 1
        assert started[0][1] == "xapp-test"
    finally:
        controller.close()


def test_reply_in_finalized_thread_short_circuits_without_invoking_runner(
    tmp_path: Path,
) -> None:
    repo, slack, llm, controller, job_id, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[],
    )
    try:
        # Approve the job first so status becomes Ready_to_Submit
        f_approve = controller.handle_finalize_action(
            action="approve",
            body={
                "event_id": "Ev_APPROVE_BEFORE_REPLY",
                "user": {"id": "U_OWNER"},
                "channel": {"id": "C_DRAFTS"},
                "message": {"ts": thread_ts},
                "actions": [{"value": job_id}],
            },
            ack=lambda: None,
        )
        assert f_approve is not None
        f_approve.result(timeout=15)

        stored = repo.get_job(job_id)
        assert stored is not None
        assert stored.status == ApplicationStatus.READY_TO_SUBMIT

        llm_calls_before = len(llm.calls)
        uploads_before = len(slack.uploaded_pdfs)

        f_reply = controller.handle_message_event(
            body={"event_id": "Ev_POST_APPROVE_REPLY"},
            event={
                "channel": "C_DRAFTS",
                "thread_ts": thread_ts,
                "ts": "1700000900.000001",
                "user": "U_OWNER",
                "text": "Can we tweak the opening line?",
            },
        )
        assert f_reply is not None
        f_reply.result(timeout=15)

        assert len(llm.calls) == llm_calls_before
        assert len(slack.uploaded_pdfs) == uploads_before
        assert any(
            msg["thread_ts"] == thread_ts
            and msg["text"] == "This job is already finalized as `Ready_to_Submit`."
            for msg in slack.posted_messages
        )
    finally:
        controller.close()


def test_pre_lock_repository_lookup_error_evicts_event_id_and_notifies(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, slack, _, controller, job_id, thread_ts = _build_drafted_job_and_controller(
        tmp_path,
        extra_llm_responses=[],
    )
    try:
        def _boom_thread(_ts: str) -> Any:
            raise RuntimeError("sqlite database is locked")

        def _boom_job(_jid: str) -> Any:
            raise RuntimeError("sqlite database is locked")

        monkeypatch.setattr(repo, "get_job_by_slack_thread_ts", _boom_thread)
        monkeypatch.setattr(repo, "get_job", _boom_job)

        with caplog.at_level(logging.ERROR):
            f_msg = controller.handle_message_event(
                body={"event_id": "Ev_PRELOCK_MSG"},
                event={
                    "channel": "C_DRAFTS",
                    "thread_ts": thread_ts,
                    "ts": "1700000950.000001",
                    "user": "U_OWNER",
                    "text": "Hello?",
                },
            )
            assert f_msg is not None
            f_msg.result(timeout=15)

            f_act = controller.handle_finalize_action(
                action="approve",
                body={
                    "event_id": "Ev_PRELOCK_ACT",
                    "user": {"id": "U_OWNER"},
                    "channel": {"id": "C_DRAFTS"},
                    "message": {"ts": thread_ts},
                    "actions": [{"value": job_id}],
                },
                ack=lambda: None,
            )
            assert f_act is not None
            f_act.result(timeout=15)

        assert any("Ev_PRELOCK_MSG" in rec.message for rec in caplog.records)
        assert any("Ev_PRELOCK_ACT" in rec.message for rec in caplog.records)
        assert any(
            "sqlite database is locked" in msg["text"] and msg["thread_ts"] == thread_ts
            for msg in slack.posted_messages
        )
        # Both event IDs were evicted on error and can be claimed again cleanly
        assert controller._claim_event_id("Ev_PRELOCK_MSG") is True
        assert controller._claim_event_id("Ev_PRELOCK_ACT") is True
    finally:
        controller.close()
