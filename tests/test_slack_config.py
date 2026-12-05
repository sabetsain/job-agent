"""Unit tests for SlackConfig schema validation, YAML loading, and fail-loud secret resolution."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from job_agent.slack.config import (
    SlackConfig,
    SlackConfigurationError,
    SlackSecrets,
    load_slack_config,
    resolve_slack_secrets,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_SLACK_CONFIG_PATH = REPO_ROOT / "config" / "slack.example.yaml"


def test_load_example_slack_config_succeeds_with_no_secrets() -> None:
    cfg = load_slack_config(EXAMPLE_SLACK_CONFIG_PATH)

    assert cfg.mode == "socket_mode"
    assert cfg.drafts_channel_id == "C0123456789"
    assert cfg.profile_updates_channel_id is None
    assert cfg.job_updates_channel_id is None
    assert cfg.allowed_user_ids == ["U0123456789"]
    assert cfg.bot_token_env == "SLACK_BOT_TOKEN"
    assert cfg.app_token_env == "SLACK_APP_TOKEN"
    assert cfg.signing_secret_env == "SLACK_SIGNING_SECRET"
    assert cfg.http_host == "0.0.0.0"
    assert cfg.http_port == 8080

    raw_text = EXAMPLE_SLACK_CONFIG_PATH.read_text(encoding="utf-8")
    assert "xoxb-" not in raw_text
    assert "xapp-" not in raw_text


def test_load_slack_config_applies_defaults_and_strips_whitespace(tmp_path: Path) -> None:
    cfg_path = tmp_path / "slack.yaml"
    cfg_path.write_text("drafts_channel_id: '  C99999999  '\n", encoding="utf-8")

    cfg = load_slack_config(cfg_path)
    assert cfg.mode == "socket_mode"
    assert cfg.drafts_channel_id == "C99999999"
    assert cfg.profile_updates_channel_id is None
    assert cfg.job_updates_channel_id is None
    assert cfg.allowed_user_ids == []
    assert cfg.bot_token_env == "SLACK_BOT_TOKEN"
    assert cfg.app_token_env == "SLACK_APP_TOKEN"
    assert cfg.signing_secret_env == "SLACK_SIGNING_SECRET"
    assert cfg.http_host == "0.0.0.0"
    assert cfg.http_port == 8080


def test_slack_config_accepts_http_mode_and_optional_channels_and_port_bounds() -> None:
    low = SlackConfig(
        mode="http",
        drafts_channel_id="C111",
        profile_updates_channel_id="C222",
        job_updates_channel_id="C333",
        allowed_user_ids=["U111", "U222"],
        http_host="127.0.0.1",
        http_port=1,
    )
    high = SlackConfig(drafts_channel_id="C111", http_port=65535)

    assert low.mode == "http"
    assert low.profile_updates_channel_id == "C222"
    assert low.job_updates_channel_id == "C333"
    assert low.allowed_user_ids == ["U111", "U222"]
    assert low.http_host == "127.0.0.1"
    assert low.http_port == 1
    assert high.http_port == 65535


@pytest.mark.parametrize(
    "payload",
    [
        {"drafts_channel_id": ""},
        {"drafts_channel_id": "   "},
        {"drafts_channel_id": "C111", "mode": "websocket"},
        {"drafts_channel_id": "C111", "http_port": 0},
        {"drafts_channel_id": "C111", "http_port": 65536},
        {"drafts_channel_id": "C111", "allowed_user_ids": [""]},
        {"drafts_channel_id": "C111", "bot_token_env": "   "},
        {"drafts_channel_id": "C111", "app_token_env": ""},
        {"drafts_channel_id": "C111", "signing_secret_env": ""},
        {"drafts_channel_id": "C111", "http_host": ""},
    ],
)
def test_slack_config_rejects_invalid_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SlackConfig.model_validate(payload)


def test_load_slack_config_rejects_non_mapping_yaml(tmp_path: Path) -> None:
    cfg_path = tmp_path / "bad.yaml"
    cfg_path.write_text("- not\n- a\n- mapping\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Expected a YAML mapping"):
        load_slack_config(cfg_path)


def test_resolve_slack_secrets_socket_mode_success_and_strips_values() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", mode="socket_mode")
    secrets = resolve_slack_secrets(
        cfg,
        environ={
            "SLACK_BOT_TOKEN": "  xoxb-test-token  ",
            "SLACK_APP_TOKEN": " xapp-test-token ",
        },
    )

    assert secrets == SlackSecrets(
        bot_token="xoxb-test-token",
        app_token="xapp-test-token",
        signing_secret=None,
    )


def test_resolve_slack_secrets_socket_mode_reads_optional_signing_secret() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", mode="socket_mode")
    secrets = resolve_slack_secrets(
        cfg,
        environ={
            "SLACK_BOT_TOKEN": "xoxb-1",
            "SLACK_APP_TOKEN": "xapp-1",
            "SLACK_SIGNING_SECRET": "sec-1",
        },
    )
    assert secrets.signing_secret == "sec-1"


def test_resolve_slack_secrets_http_mode_success_and_mode_override() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", mode="socket_mode")
    secrets = resolve_slack_secrets(
        cfg,
        mode_override="http",
        environ={
            "SLACK_BOT_TOKEN": "xoxb-http",
            "SLACK_SIGNING_SECRET": "signing-http",
        },
    )

    assert secrets == SlackSecrets(
        bot_token="xoxb-http",
        app_token=None,
        signing_secret="signing-http",
    )


def test_resolve_slack_secrets_http_mode_reads_optional_app_token() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", mode="http")
    secrets = resolve_slack_secrets(
        cfg,
        environ={
            "SLACK_BOT_TOKEN": "xoxb-http",
            "SLACK_SIGNING_SECRET": "signing-http",
            "SLACK_APP_TOKEN": "xapp-opt",
        },
    )
    assert secrets.app_token == "xapp-opt"


def test_resolve_slack_secrets_uses_os_environ_when_environ_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = SlackConfig(drafts_channel_id="C111", mode="socket_mode")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-from-env")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-from-env")
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)

    secrets = resolve_slack_secrets(cfg)
    assert secrets.bot_token == "xoxb-from-env"
    assert secrets.app_token == "xapp-from-env"
    assert secrets.signing_secret is None


def test_resolve_slack_secrets_fails_loudly_naming_missing_bot_token() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", bot_token_env="CUSTOM_BOT_TOKEN")
    with pytest.raises(SlackConfigurationError) as exc_info:
        resolve_slack_secrets(cfg, environ={"SLACK_APP_TOKEN": "xapp-1"})

    msg = str(exc_info.value)
    assert (
        msg
        == "Missing required environment variable 'CUSTOM_BOT_TOKEN' for Slack bot authentication."
    )


def test_resolve_slack_secrets_fails_loudly_on_whitespace_app_token_in_socket_mode() -> None:
    cfg = SlackConfig(drafts_channel_id="C111", app_token_env="CUSTOM_APP_TOKEN")
    with pytest.raises(SlackConfigurationError) as exc_info:
        resolve_slack_secrets(
            cfg,
            environ={"SLACK_BOT_TOKEN": "xoxb-1", "CUSTOM_APP_TOKEN": "   "},
        )

    msg = str(exc_info.value)
    assert (
        msg
        == "Missing required environment variable 'CUSTOM_APP_TOKEN' for Slack Socket Mode transport."
    )


def test_resolve_slack_secrets_fails_loudly_on_missing_signing_secret_in_http_mode() -> None:
    cfg = SlackConfig(
        drafts_channel_id="C111",
        mode="http",
        signing_secret_env="CUSTOM_SIGNING_SECRET",
    )
    with pytest.raises(SlackConfigurationError) as exc_info:
        resolve_slack_secrets(cfg, environ={"SLACK_BOT_TOKEN": "xoxb-1"})

    msg = str(exc_info.value)
    assert (
        msg
        == "Missing required environment variable 'CUSTOM_SIGNING_SECRET' for Slack HTTP Events API signing."
    )


def test_resolve_slack_secrets_rejects_invalid_mode_override() -> None:
    cfg = SlackConfig(drafts_channel_id="C111")
    with pytest.raises(SlackConfigurationError) as exc_info:
        resolve_slack_secrets(
            cfg,
            mode_override="invalid_mode",  # type: ignore[arg-type]
            environ={"SLACK_BOT_TOKEN": "xoxb-1"},
        )

    assert "invalid_mode" in str(exc_info.value)
