"""Dual-transport Slack Bolt application runtime (local Socket Mode + Cloud Run FastAPI HTTP)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from slack_bolt import App
from slack_bolt.adapter.fastapi import SlackRequestHandler
from slack_bolt.adapter.socket_mode import SocketModeHandler

from job_agent.slack.client import SlackWebClientAdapter
from job_agent.slack.config import (
    SlackConfig,
    SlackConfigurationError,
    SlackSecrets,
    resolve_slack_secrets,
)
from job_agent.slack.handlers import SlackCopilotController, register_slack_handlers


def create_bolt_app(
    *,
    config: SlackConfig,
    secrets: SlackSecrets,
    controller: SlackCopilotController,
    token_verification_enabled: bool = False,
) -> App:
    """Create a slack_bolt.App with all co-pilot handlers registered."""
    app_kwargs: dict[str, Any] = {
        "token": secrets.bot_token,
        "token_verification_enabled": token_verification_enabled,
    }
    if secrets.signing_secret is not None:
        app_kwargs["signing_secret"] = secrets.signing_secret
    else:
        app_kwargs["request_verification_enabled"] = False

    bolt_app = App(**app_kwargs)
    register_slack_handlers(bolt_app, controller)
    return bolt_app


def run_socket_mode(
    *,
    config: SlackConfig,
    controller: SlackCopilotController,
    secrets: SlackSecrets | None = None,
    environ: Mapping[str, str] | None = None,
    slack_adapter: SlackWebClientAdapter | None = None,
    handler_factory: type[SocketModeHandler] = SocketModeHandler,
) -> None:
    """Validate Socket Mode secrets + bot auth and start SocketModeHandler."""
    resolved_secrets = (
        secrets
        if secrets is not None
        else resolve_slack_secrets(config, mode_override="socket_mode", environ=environ)
    )
    if not resolved_secrets.app_token:
        raise SlackConfigurationError(
            f"Missing required environment variable '{config.app_token_env}' "
            "for Slack Socket Mode transport."
        )

    adapter = slack_adapter or SlackWebClientAdapter.from_token(resolved_secrets.bot_token)
    adapter.auth_test()

    bolt_app = create_bolt_app(
        config=config,
        secrets=resolved_secrets,
        controller=controller,
    )
    handler = handler_factory(bolt_app, resolved_secrets.app_token)
    handler.start()


def create_http_app(
    *,
    config: SlackConfig,
    controller: SlackCopilotController,
    secrets: SlackSecrets | None = None,
    environ: Mapping[str, str] | None = None,
) -> FastAPI:
    """Create a FastAPI ASGI app mounting Slack Bolt HTTP routes and GET /healthz."""
    resolved_secrets = (
        secrets
        if secrets is not None
        else resolve_slack_secrets(config, mode_override="http", environ=environ)
    )
    if not resolved_secrets.signing_secret:
        raise SlackConfigurationError(
            f"Missing required environment variable '{config.signing_secret_env}' "
            "for Slack HTTP Events API signing."
        )

    bolt_app = create_bolt_app(
        config=config,
        secrets=resolved_secrets,
        controller=controller,
    )
    request_handler = SlackRequestHandler(bolt_app)

    api = FastAPI(title="job-agent Slack Co-Pilot")

    @api.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @api.post("/slack/events")
    async def slack_events(request: Request) -> Any:
        return await request_handler.handle(request)

    @api.post("/slack/interactions")
    async def slack_interactions(request: Request) -> Any:
        return await request_handler.handle(request)

    @api.post("/slack/commands")
    async def slack_commands(request: Request) -> Any:
        return await request_handler.handle(request)

    return api
