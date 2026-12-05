"""Unit tests for Slack Block Kit card builders and SlackWebClientAdapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_agent.schemas.jobs import ApplicationStatus
from job_agent.slack.blocks import (
    APPROVE_ACTION_ID,
    APPROVED_BADGE_TEXT,
    DISMISS_ACTION_ID,
    DISMISSED_BADGE_TEXT,
    MISSING_POSTED_AT_WARNING,
    NO_MAJOR_GAPS_TEXT,
    build_finalized_job_blocks,
    build_job_review_blocks,
)
from job_agent.slack.client import SlackWebClientAdapter


def test_build_job_review_blocks_en_full_card_with_warnings_and_gaps() -> None:
    blocks = build_job_review_blocks(
        job_id="job-en-1",
        company="Nordic Cloud Systems",
        title="Junior Backend Engineer",
        location="Copenhagen, Denmark",
        work_mode="hybrid",
        language="en",
        apply_url="https://nordiccloud.example.com/jobs/1",
        fit_score=8.7,
        job_summary="Build reliable Python ingestion pipelines and REST APIs on a 6-person platform team.",
        direct_matches=["Python", "SQL", "Docker"],
        transferable_matches=[
            {"required_skill": "Terraform", "candidate_evidence": "Pulumi IaC at LEGO Group"},
            "GitLab CI via GitHub Actions",
        ],
        rationale="Strong backend match with clear IaC transferability.",
        major_gaps=["Production Go experience", "Kubernetes operator authoring"],
        missing_posted_at=True,
        remaining_warnings=["CV body trimmed tightly to 1 page"],
    )

    assert len(blocks) == 6
    assert blocks[0] == {
        "type": "header",
        "text": {"type": "plain_text", "text": "Nordic Cloud Systems — Junior Backend Engineer"},
    }
    assert blocks[1] == {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": "Copenhagen, Denmark · hybrid · EN · Fit: 8.7/10",
            }
        ],
    }
    assert blocks[2] == {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": (
                "*Job Summary*\n"
                "Build reliable Python ingestion pipelines and REST APIs on a 6-person platform team."
            ),
        },
    }
    assert blocks[3] == {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": (
                "*Fit Summary*\n"
                "• *Direct:* Python, SQL, Docker\n"
                "• *Transferable:* Terraform ← Pulumi IaC at LEGO Group; GitLab CI via GitHub Actions\n"
                "Strong backend match with clear IaC transferability.\n"
                "*Major Gaps*\n"
                "• Production Go experience\n"
                "• Kubernetes operator authoring"
            ),
        },
    }
    assert blocks[4] == {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": (
                "*Warnings*\n"
                f"{MISSING_POSTED_AT_WARNING}\n"
                "⚠️ CV body trimmed tightly to 1 page"
            ),
        },
    }

    actions = blocks[5]
    assert actions["type"] == "actions"
    assert actions["elements"] == [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Apply ↗"},
            "url": "https://nordiccloud.example.com/jobs/1",
        },
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Approve"},
            "style": "primary",
            "action_id": APPROVE_ACTION_ID,
            "value": "job-en-1",
        },
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Dismiss"},
            "style": "danger",
            "action_id": DISMISS_ACTION_ID,
            "value": "job-en-1",
        },
    ]


def test_build_job_review_blocks_da_no_gaps_no_warnings_and_description_fallback() -> None:
    blocks = build_job_review_blocks(
        job_id="job-da-1",
        company="Dansk Data",
        title="Junior Udvikler",
        location="Aarhus, Danmark",
        work_mode="onsite",
        language="da",
        apply_url="https://danskdata.dk/jobs/1",
        fit_score=None,
        job_summary="   ",
        description="  Vi udvikler skalerbare   Python-tjenester til energi-sektoren.  ",
        direct_matches=["Python"],
        major_gaps=[],
        missing_posted_at=False,
        remaining_warnings=["   "],
    )

    # No warnings block when missing_posted_at is False and remaining_warnings has no non-empty text
    assert len(blocks) == 5
    assert blocks[1]["elements"][0]["text"] == "Aarhus, Danmark · onsite · DA · Fit: N/A"
    assert (
        blocks[2]["text"]["text"]
        == "*Job Summary*\nVi udvikler skalerbare Python-tjenester til energi-sektoren."
    )
    assert f"*Major Gaps*\n{NO_MAJOR_GAPS_TEXT}" in blocks[3]["text"]["text"]
    assert blocks[4]["type"] == "actions"


def test_build_job_review_blocks_empty_fallbacks_and_header_truncation() -> None:
    long_company = "A" * 100
    long_title = "B" * 100
    blocks = build_job_review_blocks(
        job_id="job-min",
        company=long_company,
        title=long_title,
        location="Remote",
        work_mode="remote",
        language="en",
        apply_url="   ",
        fit_score=7.0,
        job_summary="",
        description="",
        transferable_matches=[{"required_skill": "AWS"}, {"candidate_evidence": "GCP"}, {"required_skill": ""}],
    )

    assert len(blocks[0]["text"]["text"]) == 150
    assert blocks[2]["text"]["text"] == "*Job Summary*\nNo job summary available."
    assert "• *Transferable:* AWS; GCP" in blocks[3]["text"]["text"]
    # Blank apply_url omits Apply button, leaving Approve and Dismiss
    action_ids = [el.get("action_id") for el in blocks[-1]["elements"]]
    assert action_ids == [APPROVE_ACTION_ID, DISMISS_ACTION_ID]


def test_build_job_review_blocks_fit_summary_unavailable_when_empty() -> None:
    blocks = build_job_review_blocks(
        job_id="job-nofit",
        company="Acme",
        title="Engineer",
        location="Copenhagen",
        work_mode="hybrid",
        language="en",
        apply_url="https://acme.example.com/apply",
    )
    assert len(blocks) == 5
    assert blocks[2]["text"]["text"] == "*Job Summary*\nNo job summary available."
    assert "*Fit Summary*\nFit summary unavailable.\n*Major Gaps*\nNo major gaps flagged" == (
        blocks[3]["text"]["text"]
    )
    assert blocks[4]["type"] == "actions"


def test_build_finalized_job_blocks_approved_replaces_buttons_and_preserves_apply() -> None:
    blocks = build_finalized_job_blocks(
        final_status=ApplicationStatus.READY_TO_SUBMIT,
        company="Nordic Cloud Systems",
        title="Junior Backend Engineer",
        location="Copenhagen, Denmark",
        work_mode="hybrid",
        language="en",
        apply_url="https://nordiccloud.example.com/jobs/1",
        fit_score=8.7,
        job_summary="Build Python APIs.",
        direct_matches=["Python"],
        missing_posted_at=True,
    )

    assert blocks[1]["elements"][0]["text"] == "Copenhagen, Denmark · hybrid · EN · Fit: 8.7/10"
    assert blocks[2]["text"]["text"] == "*Job Summary*\nBuild Python APIs."
    assert blocks[4]["text"]["text"] == f"*Warnings*\n{MISSING_POSTED_AT_WARNING}"
    assert blocks[-2] == {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"*Status:* {APPROVED_BADGE_TEXT}"},
    }
    assert blocks[-1] == {
        "type": "actions",
        "elements": [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Apply ↗"},
                "url": "https://nordiccloud.example.com/jobs/1",
            }
        ],
    }
    serialized = str(blocks)
    assert APPROVE_ACTION_ID not in serialized
    assert DISMISS_ACTION_ID not in serialized


def test_build_finalized_job_blocks_dismissed_defaults_and_description_fallback() -> None:
    blocks_defaults = build_finalized_job_blocks(
        final_status="Rejected",
        company="Nordic Cloud Systems",
        title="Junior Backend Engineer",
        location="Copenhagen, Denmark",
        work_mode="hybrid",
        language="en",
        apply_url="",
    )

    assert len(blocks_defaults) == 5
    assert blocks_defaults[2]["text"]["text"] == "*Job Summary*\nNo job summary available."
    assert blocks_defaults[3]["text"]["text"] == (
        "*Fit Summary*\nFit summary unavailable.\n*Major Gaps*\nNo major gaps flagged"
    )
    assert blocks_defaults[-1] == {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"*Status:* {DISMISSED_BADGE_TEXT}"},
    }
    assert not any(b["type"] == "actions" for b in blocks_defaults)

    blocks_desc = build_finalized_job_blocks(
        final_status="Rejected",
        company="Nordic Cloud Systems",
        title="Junior Backend Engineer",
        location="Copenhagen, Denmark",
        work_mode="hybrid",
        language="en",
        apply_url="",
        description="Fallback description summary for finalized card.",
    )
    assert (
        blocks_desc[2]["text"]["text"]
        == "*Job Summary*\nFallback description summary for finalized card."
    )


def test_build_finalized_job_blocks_rejects_non_final_status() -> None:
    with pytest.raises(ValueError, match="Unsupported finalized status"):
        build_finalized_job_blocks(
            final_status=ApplicationStatus.PENDING_REVIEW,
            company="Acme",
            title="Engineer",
            location="Copenhagen",
            work_mode="hybrid",
            language="en",
            apply_url="https://acme.example.com",
        )


def test_build_job_review_blocks_enforces_3000_char_section_text_limit() -> None:
    # Exact boundary: "*Job Summary*\n" is 14 chars, so 2986 chars == 3000 total (not truncated)
    exact_summary = "S" * 2986
    exact_blocks = build_job_review_blocks(
        job_id="job-exact",
        company="Acme",
        title="Engineer",
        location="Remote",
        work_mode="remote",
        language="en",
        apply_url="https://acme.example.com",
        job_summary=exact_summary,
    )
    assert len(exact_blocks[2]["text"]["text"]) == 3000
    assert exact_blocks[2]["text"]["text"] == f"*Job Summary*\n{exact_summary}"
    assert not exact_blocks[2]["text"]["text"].endswith("...")

    # Over-limit: 3001+ chars on Job Summary, Fit Summary + Major Gaps, and Warnings
    over_summary = "S" * 2987
    blocks = build_job_review_blocks(
        job_id="job-overflow",
        company="Acme",
        title="Engineer",
        location="Remote",
        work_mode="remote",
        language="en",
        apply_url="https://acme.example.com",
        job_summary=over_summary,
        direct_matches=["Python"],
        rationale="R" * 1500,
        major_gaps=[f"Gap {i}: " + ("G" * 120) for i in range(25)],
        missing_posted_at=True,
        remaining_warnings=[f"Warn {i}: " + ("W" * 150) for i in range(25)],
    )

    summary_text = blocks[2]["text"]["text"]
    fit_text = blocks[3]["text"]["text"]
    warnings_text = blocks[4]["text"]["text"]

    assert len(summary_text) == 3000
    assert summary_text == f"*Job Summary*\n{'S' * 2983}..."

    assert len(fit_text) == 3000
    assert fit_text.startswith("*Fit Summary*\n")
    assert fit_text.endswith("...")

    assert len(warnings_text) == 3000
    assert warnings_text.startswith("*Warnings*\n")
    assert warnings_text.endswith("...")


class _FakeWebClient:
    """Minimal fake slack_sdk.WebClient recording calls for adapter tests."""

    def __init__(self, *, upload_response: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._upload_response = upload_response or {"ok": True, "file": {"id": "F123456"}}

    def auth_test(self) -> dict[str, Any]:
        self.calls.append(("auth_test", {}))
        return {"ok": True, "user_id": "UBOT"}

    def chat_postMessage(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat_postMessage", kwargs))
        return {"ok": True, "ts": "1733400000.000100"}

    def chat_update(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat_update", kwargs))
        return {"ok": True}

    def chat_postEphemeral(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("chat_postEphemeral", kwargs))
        return {"ok": True}

    def files_upload_v2(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("files_upload_v2", kwargs))
        return self._upload_response


def test_slack_web_client_adapter_delegates_and_uses_files_upload_v2(tmp_path: Path) -> None:
    pdf_path = tmp_path / "cv.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 test")

    fake = _FakeWebClient(upload_response={"ok": True, "files": [{"id": "F999888"}]})
    adapter = SlackWebClientAdapter(fake)  # type: ignore[arg-type]

    auth = adapter.auth_test()
    assert auth["user_id"] == "UBOT"

    ts = adapter.post_message(channel="C1", text="hi", blocks=[{"type": "divider"}], thread_ts="1.1")
    assert ts == "1733400000.000100"

    adapter.update_message(channel="C1", ts="1.1", text="updated", blocks=[])
    adapter.post_ephemeral(channel="C1", user="U1", text="ephemeral", thread_ts="1.1")
    file_id = adapter.upload_pdf(
        channel="C1",
        thread_ts="1.1",
        file_path=pdf_path,
        title="Tailored CV",
        initial_comment="Attached CV",
    )

    assert file_id == "F999888"
    method_names = [name for name, _ in fake.calls]
    assert method_names == [
        "auth_test",
        "chat_postMessage",
        "chat_update",
        "chat_postEphemeral",
        "files_upload_v2",
    ]
    upload_kwargs = fake.calls[-1][1]
    assert upload_kwargs["channel"] == "C1"
    assert upload_kwargs["thread_ts"] == "1.1"
    assert upload_kwargs["filename"] == "cv.pdf"
    assert upload_kwargs["title"] == "Tailored CV"
    assert upload_kwargs["initial_comment"] == "Attached CV"


def test_slack_web_client_adapter_raises_on_missing_pdf_file(tmp_path: Path) -> None:
    adapter = SlackWebClientAdapter(_FakeWebClient())  # type: ignore[arg-type]
    with pytest.raises(FileNotFoundError, match="Cannot upload missing PDF file"):
        adapter.upload_pdf(
            channel="C1",
            thread_ts="1.1",
            file_path=tmp_path / "missing.pdf",
            title="Missing",
        )
