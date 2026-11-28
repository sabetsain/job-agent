## ADDED Requirements

### Requirement: SlackConfig YAML schema and validation
The system SHALL define a Pydantic v2 `SlackConfig` schema and YAML loader (`load_slack_config`, with `config/slack.example.yaml` committed as template) validating:
- `mode`: `"socket_mode"` (default) or `"http"`,
- `drafts_channel_id`: non-empty Slack channel ID for `#job-drafts`,
- optional `profile_updates_channel_id` (`#profile-updates`) and `job_updates_channel_id` (`#job-updates`),
- `allowed_user_ids`: list of authorized Slack user IDs,
- `bot_token_env` (default `"SLACK_BOT_TOKEN"`), `app_token_env` (default `"SLACK_APP_TOKEN"`), and `signing_secret_env` (default `"SLACK_SIGNING_SECRET"`),
- `http_host` (default `"0.0.0.0"`) and `http_port` (default `8080`, `1 <= http_port <= 65535`).
Slack tokens and signing secrets MUST be read strictly from environment variables and MUST never be stored in YAML config files.

#### Scenario: Load valid config/slack.yaml for Socket Mode
- **WHEN** `load_slack_config` reads a valid `config/slack.yaml` with `mode: socket_mode` and a non-empty `drafts_channel_id`
- **THEN** it SHALL return a validated `SlackConfig` instance

#### Scenario: Reject empty drafts_channel_id or invalid transport mode
- **WHEN** `config/slack.yaml` sets `drafts_channel_id` to an empty string or `mode` to an unsupported value
- **THEN** Pydantic validation MUST raise a `ValidationError`
