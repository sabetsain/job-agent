"""Injectable SlackClient protocol and live slack_sdk.WebClient adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from slack_sdk import WebClient


class SlackClient(Protocol):
    """Injectable protocol for Slack messaging and PDF uploads (offline unit-testable)."""

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> str:
        """Post a message to a channel or thread and return its Slack message ts."""
        ...

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        """Update an existing Slack message in place (e.g. parent Block Kit card)."""
        ...

    def post_ephemeral(
        self,
        *,
        channel: str,
        user: str,
        text: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        """Post an ephemeral message visible only to a specific user."""
        ...

    def upload_pdf(
        self,
        *,
        channel: str,
        thread_ts: str,
        file_path: Path | str,
        title: str,
        initial_comment: str | None = None,
    ) -> str:
        """Upload a PDF file into a Slack thread via files_upload_v2 and return its file ID."""
        ...


def _extract_uploaded_file_id(response: Any) -> str:
    """Extract the uploaded Slack file ID from a files_upload_v2 response."""
    data = response.data if hasattr(response, "data") and isinstance(response.data, dict) else response
    if isinstance(data, dict):
        single_file = data.get("file")
        if isinstance(single_file, dict) and single_file.get("id"):
            return str(single_file["id"])
        files = data.get("files")
        if isinstance(files, list) and files:
            first = files[0]
            if isinstance(first, dict) and first.get("id"):
                return str(first["id"])
    raise RuntimeError("Slack files_upload_v2 response did not include an uploaded file ID.")


class SlackWebClientAdapter:
    """Live SlackClient implementation backed by slack_sdk.WebClient."""

    def __init__(self, client: WebClient) -> None:
        self._client = client

    @classmethod
    def from_token(cls, token: str) -> SlackWebClientAdapter:
        """Construct an adapter from a Slack bot OAuth token."""
        return cls(WebClient(token=token))

    def auth_test(self) -> dict[str, Any]:
        """Verify bot authentication via Slack auth.test and return the response payload."""
        response = self._client.auth_test()
        data = response.data if hasattr(response, "data") else dict(response)
        if not isinstance(data, dict) or not data.get("ok", True):
            raise RuntimeError(f"Slack auth.test failed: {data!r}")
        return dict(data)

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {
            "channel": channel,
            "text": text,
        }
        if blocks is not None:
            kwargs["blocks"] = blocks
        if thread_ts is not None:
            kwargs["thread_ts"] = thread_ts
        response = self._client.chat_postMessage(**kwargs)
        ts = response.get("ts")
        if not ts:
            raise RuntimeError("Slack chat_postMessage response did not include 'ts'.")
        return str(ts)

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {
            "channel": channel,
            "ts": ts,
            "text": text,
        }
        if blocks is not None:
            kwargs["blocks"] = blocks
        self._client.chat_update(**kwargs)

    def post_ephemeral(
        self,
        *,
        channel: str,
        user: str,
        text: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {
            "channel": channel,
            "user": user,
            "text": text,
        }
        if thread_ts is not None:
            kwargs["thread_ts"] = thread_ts
        if blocks is not None:
            kwargs["blocks"] = blocks
        self._client.chat_postEphemeral(**kwargs)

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
        if not path.is_file():
            raise FileNotFoundError(f"Cannot upload missing PDF file: {path}")
        kwargs: dict[str, Any] = {
            "channel": channel,
            "thread_ts": thread_ts,
            "file": str(path),
            "filename": path.name,
            "title": title,
        }
        if initial_comment is not None:
            kwargs["initial_comment"] = initial_comment
        response = self._client.files_upload_v2(**kwargs)
        return _extract_uploaded_file_id(response)
