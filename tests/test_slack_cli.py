"""Offline CLI tests for job-agent draft --notify-slack, run --notify-slack, and slack serve."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from job_agent import cli
from job_agent.schemas.jobs import ApplicationStatus, JobPosting, WorkMode
from job_agent.sources.runner import IngestionFetchResult
from job_agent.storage.repository import JobRepository
from tests.test_slack_handlers import (
    FakeSlackClient,
    ScriptedLLMClient,
    _passing_draft_responses,
    _passing_scoring_evidence,
)

runner = CliRunner()


def _write_slack_yaml(path: Path, mode: str = "socket_mode") -> Path:
    path.write_text(
        f"mode: {mode}\n"
        "drafts_channel_id: C_DRAFTS\n"
        "allowed_user_ids:\n"
        "  - U_OWNER\n",
        encoding="utf-8",
    )
    return path


def test_draft_notify_slack_recovers_unposted_pending_review_when_zero_queued(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    checkpoints = tmp_path / "checkpoints.db"
    drafts_dir = tmp_path / "drafts"
    slack_cfg = _write_slack_yaml(tmp_path / "slack.yaml")

    cv_pdf = tmp_path / "cv.pdf"
    cl_pdf = tmp_path / "cover_letter.pdf"
    cv_pdf.write_bytes(b"%PDF-1.4\n%cv\n")
    cl_pdf.write_bytes(b"%PDF-1.4\n%cl\n")

    repo = JobRepository(db_path)
    posting = JobPosting(
        job_id="job-recover-1",
        source="manual",
        title="Junior Backend Engineer",
        company="Nordic Cloud",
        location="Copenhagen, Denmark",
        work_mode=WorkMode.HYBRID,
        language="en",
        apply_url="https://example.com/jobs/recover-1",
        description="Build reliable Python services in Copenhagen.",
        posted_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    )
    repo.insert_job(posting, status=ApplicationStatus.PENDING_REVIEW)
    repo.update_job(
        posting.job_id,
        cv_pdf_path=str(cv_pdf),
        cover_letter_pdf_path=str(cl_pdf),
        fit_score=8.5,
    )

    fake_slack = FakeSlackClient()
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setattr(cli, "_default_llm_client_factory", lambda _: ScriptedLLMClient([]))
    monkeypatch.setattr(cli, "_default_slack_client_factory", lambda _: fake_slack)

    result = runner.invoke(
        cli.app,
        [
            "draft",
            "--preferences",
            "config/target_roles.example.yaml",
            "--profile",
            "config/master_profile.example.yaml",
            "--llm-config",
            "config/llm.example.yaml",
            "--db",
            str(db_path),
            "--checkpoints",
            str(checkpoints),
            "--drafts-dir",
            str(drafts_dir),
            "--notify-slack",
            "--slack-config",
            str(slack_cfg),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "No queued jobs to draft" in result.output
    assert "Published 1 job(s) to Slack." in result.output

    persisted = repo.get_job("job-recover-1")
    assert persisted is not None
    assert persisted.slack_thread_ts is not None
    assert persisted.slack_cv_file_id is not None
    assert persisted.slack_cover_letter_file_id is not None
    assert len(fake_slack.posted_messages) == 1
    assert len(fake_slack.uploaded_pdfs) == 2


def test_run_notify_slack_executes_ingest_score_draft_and_publishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yaml

    from tests.test_tailoring_graph import _sample_profile

    db_path = tmp_path / "jobs.db"
    checkpoints = tmp_path / "checkpoints.db"
    drafts_dir = tmp_path / "drafts"
    slack_cfg = _write_slack_yaml(tmp_path / "slack.yaml")
    profile_path = tmp_path / "master_profile.yaml"
    profile_path.write_text(
        yaml.safe_dump(_sample_profile().model_dump(), sort_keys=False),
        encoding="utf-8",
    )

    posting = JobPosting(
        job_id="job-daily-1",
        source="arbeitnow",
        title="Junior Backend Engineer",
        company="Nordic Cloud Systems",
        location="Copenhagen, Denmark",
        work_mode=WorkMode.HYBRID,
        language="en",
        apply_url="https://nordiccloud.example.com/jobs/daily-1",
        description="Build reliable Python ingestion services and SQL pipelines in Copenhagen.",
        posted_at=datetime.now(UTC),
    )

    from job_agent import pipeline as pipeline_module

    monkeypatch.setattr(
        pipeline_module,
        "fetch_all_sources",
        lambda _cfg: IngestionFetchResult(postings=[posting], errors=[]),
    )
    llm = ScriptedLLMClient([_passing_scoring_evidence(), *_passing_draft_responses()])
    fake_slack = FakeSlackClient()
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setattr(cli, "_default_llm_client_factory", lambda _: llm)
    monkeypatch.setattr(cli, "_default_slack_client_factory", lambda _: fake_slack)

    result = runner.invoke(
        cli.app,
        [
            "run",
            "--preferences",
            "config/target_roles.example.yaml",
            "--sources",
            "config/sources.example.yaml",
            "--profile",
            str(profile_path),
            "--llm-config",
            "config/llm.example.yaml",
            "--db",
            str(db_path),
            "--checkpoints",
            str(checkpoints),
            "--drafts-dir",
            str(drafts_dir),
            "--notify-slack",
            "--slack-config",
            str(slack_cfg),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Ingestion complete:" in result.output
    assert "Scoring complete:" in result.output
    assert "Published 1 job(s) to Slack." in result.output

    repo = JobRepository(db_path)
    persisted = repo.get_job("job-daily-1")
    assert persisted is not None
    assert persisted.status == ApplicationStatus.PENDING_REVIEW
    assert persisted.slack_thread_ts is not None
    assert persisted.slack_cv_file_id is not None
    assert persisted.slack_cover_letter_file_id is not None


def test_slack_serve_fails_loudly_when_secrets_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slack_cfg = _write_slack_yaml(tmp_path / "slack.yaml", mode="socket_mode")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_APP_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)

    result = runner.invoke(
        cli.app,
        [
            "slack",
            "serve",
            "--slack-config",
            str(slack_cfg),
        ],
    )
    assert result.exit_code != 0
    assert "SLACK_BOT_TOKEN" in result.output


def test_slack_serve_dispatches_socket_mode_and_http_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slack_cfg = _write_slack_yaml(tmp_path / "slack.yaml", mode="socket_mode")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test-token")
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "signing-secret-test")
    monkeypatch.setattr(cli, "_default_llm_client_factory", lambda _: ScriptedLLMClient([]))
    monkeypatch.setattr(cli, "_default_slack_client_factory", lambda _: FakeSlackClient())

    socket_calls: list[dict[str, Any]] = []
    http_calls: list[tuple[Any, str, int]] = []

    monkeypatch.setattr(
        cli,
        "run_socket_mode",
        lambda **kwargs: socket_calls.append(kwargs),
    )
    monkeypatch.setattr(
        cli.uvicorn,
        "run",
        lambda app_obj, host, port: http_calls.append((app_obj, host, port)),
    )

    # 1. Socket mode using "socket" alias
    res_socket = runner.invoke(
        cli.app,
        [
            "slack",
            "serve",
            "--mode",
            "socket",
            "--slack-config",
            str(slack_cfg),
            "--preferences",
            "config/target_roles.example.yaml",
            "--profile",
            "config/master_profile.example.yaml",
            "--llm-config",
            "config/llm.example.yaml",
            "--db",
            str(tmp_path / "jobs.db"),
            "--checkpoints",
            str(tmp_path / "checkpoints.db"),
            "--drafts-dir",
            str(tmp_path / "drafts"),
        ],
    )
    assert res_socket.exit_code == 0, res_socket.output
    assert len(socket_calls) == 1

    # 2. HTTP mode
    res_http = runner.invoke(
        cli.app,
        [
            "slack",
            "serve",
            "--mode",
            "http",
            "--slack-config",
            str(slack_cfg),
            "--preferences",
            "config/target_roles.example.yaml",
            "--profile",
            "config/master_profile.example.yaml",
            "--llm-config",
            "config/llm.example.yaml",
            "--db",
            str(tmp_path / "jobs.db"),
            "--checkpoints",
            str(tmp_path / "checkpoints.db"),
            "--drafts-dir",
            str(tmp_path / "drafts"),
        ],
    )
    assert res_http.exit_code == 0, res_http.output
    assert len(http_calls) == 1
    assert http_calls[0][1] == "0.0.0.0"
    assert http_calls[0][2] == 8080
