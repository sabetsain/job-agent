"""Slack co-pilot adapter package for job-agent."""

from job_agent.slack.app import create_bolt_app, create_http_app, run_socket_mode
from job_agent.slack.blocks import (
    APPROVE_ACTION_ID,
    APPROVED_BADGE_TEXT,
    DISMISS_ACTION_ID,
    DISMISSED_BADGE_TEXT,
    NO_MAJOR_GAPS_TEXT,
    build_finalized_job_blocks,
    build_job_review_blocks,
)
from job_agent.slack.client import SlackClient, SlackWebClientAdapter
from job_agent.slack.config import (
    SlackConfig,
    SlackConfigurationError,
    SlackSecrets,
    SlackTransportMode,
    load_slack_config,
    resolve_slack_secrets,
)
from job_agent.slack.handlers import (
    ADD_JOB_COMMAND,
    ADDING_JOB_MESSAGE,
    BUSY_THREAD_MESSAGE,
    SlackCopilotController,
    register_slack_handlers,
)
from job_agent.slack.publisher import (
    PublishedDraft,
    build_card_kwargs_from_job,
    publish_draft_to_slack,
    publish_unposted_review_jobs,
)

__all__ = [
    "ADDING_JOB_MESSAGE",
    "ADD_JOB_COMMAND",
    "APPROVED_BADGE_TEXT",
    "APPROVE_ACTION_ID",
    "BUSY_THREAD_MESSAGE",
    "DISMISSED_BADGE_TEXT",
    "DISMISS_ACTION_ID",
    "NO_MAJOR_GAPS_TEXT",
    "PublishedDraft",
    "SlackClient",
    "SlackConfig",
    "SlackConfigurationError",
    "SlackCopilotController",
    "SlackSecrets",
    "SlackTransportMode",
    "SlackWebClientAdapter",
    "build_card_kwargs_from_job",
    "build_finalized_job_blocks",
    "build_job_review_blocks",
    "create_bolt_app",
    "create_http_app",
    "load_slack_config",
    "publish_draft_to_slack",
    "publish_unposted_review_jobs",
    "register_slack_handlers",
    "resolve_slack_secrets",
    "run_socket_mode",
]
