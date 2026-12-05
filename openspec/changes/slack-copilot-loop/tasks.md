## 1. Dependencies, Config & Secrets Hygiene

- [x] 1.1 Add `slack-bolt`, `slack-sdk`, `fastapi`, and `uvicorn` to `pyproject.toml` and refresh `uv.lock`.
- [x] 1.2 Create `src/job_agent/slack/config.py` with the `SlackConfig` Pydantic v2 schema and `load_slack_config` YAML loader, plus `config/slack.example.yaml`.
- [x] 1.3 Update `.env.example` to document `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET`, and verify `.gitignore` / `.antigravityignore` shield `config/slack.yaml` if needed.
- [x] 1.4 Add unit tests for `SlackConfig` validation and fail-loud missing env-var checks in `tests/test_slack_config.py`.

## 2. State Store Extensions & Job Summary Field

- [x] 2.1 Update `src/job_agent/storage/repository.py` to add `slack_cv_file_id` and `slack_cover_letter_file_id` to `StoredJob`, `CREATE TABLE`, `update_job()`, and non-destructive `ALTER TABLE` startup migration for existing SQLite databases.
- [x] 2.2 Add `get_job_by_slack_thread_ts(thread_ts: str) -> StoredJob | None` and `list_unposted_review_jobs() -> list[StoredJob]` to `JobRepository`.
- [x] 2.3 Add `job_summary: str` to `TailoringPlan` (`src/job_agent/graph/state.py`), update `src/job_agent/prompts/planner.md` to emit a concise 2–3 sentence summary of the role itself, and expose `job_summary` on the `human_review` interrupt payload (with deterministic fallback to a truncated excerpt of `posting.description`).
- [x] 2.4 Add storage and planner/state tests covering non-destructive migration, `slack_thread_ts` lookup, file ID persistence, unposted `Pending_Review` recovery, and `job_summary` fallback.

## 3. Slack Client Protocol & Block Kit Builders

- [x] 3.1 Implement `src/job_agent/slack/blocks.py` with deterministic Block Kit builders: `build_job_review_blocks(...)` (header, metadata, **Job Summary**, **Fit Summary**, major gaps, `missing_posted_at` + `remaining_warnings` banners, `[Apply ↗]`, `[Approve]`, `[Dismiss]`) and `build_finalized_job_blocks(...)` (replacing action buttons with approved/dismissed status badge while preserving `[Apply ↗]`).
- [x] 3.2 Implement `src/job_agent/slack/client.py` defining the injectable `SlackClient` protocol (`post_message`, `update_message`, `post_ephemeral`, `upload_pdf`) and the live `SlackWebClientAdapter` wrapping `slack_sdk.WebClient` (using `files_upload_v2` and returning uploaded Slack file IDs).
- [x] 3.3 Add unit tests for Block Kit rendering (EN/DA, Job Summary + Fit Summary, warnings, major gaps, finalized states) in `tests/test_slack_blocks.py`.

## 4. Publisher, Thread HITL Handlers & Deterministic Manual Drop (`/add-job`)

- [x] 4.1 Implement `src/job_agent/slack/publisher.py` (`publish_draft_to_slack`) to post the parent review card to `#job-drafts`, upload CV and Cover Letter PDFs into its `thread_ts`, and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` in SQLite.
- [x] 4.2 Implement `src/job_agent/slack/handlers.py` wiring:
  - `#job-drafts` thread reply routing (`bot_id`/subtype/channel/`allowed_user_ids` loop prevention, `event_id` deduplication with eviction on failure, deterministic immediate ack + background worker + per-`thread_ts` lock with `finally:` cleanup, fail-loud error logging + in-thread error notification on worker failure, `status_callback` posting `"Workshopping now..."`, `CHAT` reply without PDF upload, `REITERATE` uploading revised PDFs and updating file IDs),
  - Block Kit `job_approve` and `job_dismiss` action handlers (idempotent finalization, `chat_update` on parent card, in-thread confirmation),
  - deterministic `/add-job` slash command (immediate ephemeral `"Adding and evaluating job..."` ack → `submit_manual_job` failing loudly ephemerally on `ManualDropError` → drop-and-explain ephemerally on `PreFiltered_Out` or `Scored_Out` → draft and publish `#job-drafts` thread only when `Queued_For_Drafting`).
- [x] 4.3 Add comprehensive offline integration tests in `tests/test_slack_handlers.py` with mocked `SlackClient` and `StructuredLLMClient` covering every requirement and edge case (concurrent replies, duplicate `event_id`, fail-loud worker crash + clean retry, duplicate button clicks, bot/unauthorized-user loop prevention, and `/add-job` fail-loud / drop-and-explain / passing paths).

## 5. Dual-Transport Runtime, Manual-First Daily CLI & Final Verification

- [x] 5.1 Implement `src/job_agent/slack/app.py` assembling the `slack_bolt.App` and providing both `run_socket_mode(...)` (local runs) and `create_http_app(...)` (FastAPI + `SlackRequestHandler` + `GET /healthz` for Cloud Run HTTPS).
- [x] 5.2 Extend `src/job_agent/cli.py` with `job-agent slack serve [--mode socket_mode|http]`, `job-agent draft --notify-slack`, and `job-agent run --notify-slack` (full manual daily cycle `ingest -> score -> draft --notify-slack` reused directly by cron / Cloud Scheduler, including recovery of unposted `Pending_Review` jobs), and add CLI tests.
- [x] 5.3 Update `README.md` with Slack App setup (required Bot Token Scopes, local Socket Mode vs. Cloud Run HTTPS HTTP mode, and CLI commands) and extend `pyproject.toml` `mutmut` targets to include `src/job_agent/slack/config.py` and `src/job_agent/slack/blocks.py`.
- [x] 5.4 Run full `.venv/bin/pytest -v`, `.venv/bin/mutmut run`, and verify zero drift with `docs/INTENT.md`.
