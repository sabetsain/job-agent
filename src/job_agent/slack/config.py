"""Slack co-pilot configuration schema, YAML loader, and environment secret resolution."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from job_agent.schemas._common import NonEmptyStr, load_yaml_mapping

SlackTransportMode = Literal["socket_mode", "http"]


class SlackConfigurationError(RuntimeError):
    """Raised when required Slack secret environment variables or transport settings are invalid."""


class SlackConfig(BaseModel):
    """Configuration for the Slack co-pilot transport, routing, allowlist, and secret env vars."""

    mode: SlackTransportMode = "socket_mode"
    drafts_channel_id: NonEmptyStr
    profile_updates_channel_id: NonEmptyStr | None = None
    job_updates_channel_id: NonEmptyStr | None = None
    allowed_user_ids: list[NonEmptyStr] = Field(default_factory=list)
    bot_token_env: NonEmptyStr = "SLACK_BOT_TOKEN"
    app_token_env: NonEmptyStr = "SLACK_APP_TOKEN"
    signing_secret_env: NonEmptyStr = "SLACK_SIGNING_SECRET"
    http_host: NonEmptyStr = "0.0.0.0"
    http_port: int = Field(default=8080, ge=1, le=65535)


@dataclass(frozen=True)
class SlackSecrets:
    """Resolved Slack secrets loaded strictly from environment variables."""

    bot_token: str
    app_token: str | None = None
    signing_secret: str | None = None


def load_slack_config(path: Path | str) -> SlackConfig:
    """Load and validate SlackConfig from a YAML file."""
    data = load_yaml_mapping(path)
    return SlackConfig.model_validate(data)


def _read_optional_env(env: Mapping[str, str], env_name: str) -> str | None:
    value = env.get(env_name, "").strip()
    return value or None


def _require_env(env: Mapping[str, str], env_name: str, purpose: str) -> str:
    value = _read_optional_env(env, env_name)
    if value is None:
        raise SlackConfigurationError(
            f"Missing required environment variable '{env_name}' for Slack {purpose}."
        )
    return value


def resolve_slack_secrets(
    config: SlackConfig,
    *,
    mode_override: SlackTransportMode | None = None,
    environ: Mapping[str, str] | None = None,
) -> SlackSecrets:
    """Resolve required Slack secrets from the environment for the active transport mode."""
    env = os.environ if environ is None else environ
    active_mode = config.mode if mode_override is None else mode_override
    if active_mode not in ("socket_mode", "http"):
        raise SlackConfigurationError(
            f"Unsupported Slack transport mode '{active_mode}'. Expected 'socket_mode' or 'http'."
        )

    bot_token = _require_env(env, config.bot_token_env, "bot authentication")
    if active_mode == "socket_mode":
        app_token = _require_env(env, config.app_token_env, "Socket Mode transport")
        signing_secret = _read_optional_env(env, config.signing_secret_env)
    else:
        app_token = _read_optional_env(env, config.app_token_env)
        signing_secret = _require_env(env, config.signing_secret_env, "HTTP Events API signing")

    return SlackSecrets(
        bot_token=bot_token,
        app_token=app_token,
        signing_secret=signing_secret,
    )
