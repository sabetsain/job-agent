## 1. Dependencies, Config & Secrets Hygiene

- [ ] 1.1 Add `slack-bolt`, `slack-sdk`, `fastapi`, and `uvicorn` to `pyproject.toml` and refresh `uv.lock`.
- [ ] 1.2 Create `src/job_agent/slack/config.py` with the `SlackConfig` Pydantic v2 schema and `load_slack_config` YAML loader, plus `config/slack.example.yaml`.
- [ ] 1.3 Update `.env.example` to document `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET`, and verify `.gitignore` / `.antigravityignore` shield `config/slack.yaml` if needed.
- [ ] 1.4 Add unit tests for `SlackConfig` validation and fail-loud missing env-var checks in `tests/test_slack_config.py`.

## 2. State Store Extensions (Slack File IDs & Thread Lookup)

- [ ] 2.1 Update `src/job_agent/storage/repository.py` to add `slack_cv_file_id` and `slack_cover_letter_file_id` to `StoredJob`, `CREATE TABLE`, `update_job()`, and non-destructive `ALTER TABLE` startup migration for existing SQLite databases.
- [ ] 2.2 Add `get_job_by_slack_thread_ts(thread_ts: str) -> StoredJob | None` and `list_unposted_review_jobs() -> list[StoredJob]` to `JobRepository`.
- [ ] 2.3 Add storage tests covering non-destructive migration, `slack_thread_ts` lookup, file ID persistence, and unposted `Pending_Review` recovery.

## 3. Slack Client Protocol & Block Kit Builders

- [ ] 3.1 Implement `src/job_agent/slack/blocks.py` with deterministic Block Kit builders: `build_job_review_blocks(...)` (header, metadata, fit breakdown, major gaps, `missing_posted_at` + `remaining_warnings` banners, `[Apply ↗]`, `[Approve]`, `[Dismiss]`) and `build_finalized_job_blocks(...)` (replacing action buttons with approved/dismissed status badge while preserving `[Apply ↗]`).
- [ ] 3.2 Implement `src/job_agent/slack/client.py` defining the injectable `SlackClient` protocol (`post_message`, `update_message`, `post_ephemeral`, `upload_pdf`) and the live `SlackWebClientAdapter` wrapping `slack_sdk.WebClient` (using `files_upload_v2` and returning uploaded Slack file IDs).
- [ ] 3.3 Add unit tests for Block Kit rendering (EN/DA, warnings, major gaps, finalized states) in `tests/test_slack_blocks.py`.

## 4. Publisher, Thread HITL Handlers & Manual Drop (`/add-job`)

- [ ] 4.1 Implement `src/job_agent/slack/publisher.py` (`publish_draft_to_slack`) to post the parent review card to `#job-drafts`, upload CV and Cover Letter PDFs into its `thread_ts`, and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` in SQLite.
- [ ] 4.2 Implement `src/job_agent/slack/handlers.py` wiring:
  - `#job-drafts` thread reply routing (`bot_id`/subtype/channel/`allowed_user_ids` filtering, `event_id` deduplication, immediate ack + background worker + per-`thread_ts` lock, `status_callback` posting `"Workshopping now..."`, `CHAT` reply without PDF upload, `REITERATE` uploading revised PDFs and updating file IDs),
  - Block Kit `job_approve` and `job_dismiss` action handlers (idempotent finalization, `chat_update` on parent card, in-thread confirmation),
  - `/add-job` slash command (reusing `submit_manual_job` + Stage 1 scoring + immediate drafting/publishing, failing loudly ephemerally on `ManualDropError`).
- [ ] 4.3 Add comprehensive offline integration tests in `tests/test_slack_handlers.py` with mocked `SlackClient` and `StructuredLLMClient` covering every requirement and edge case (including concurrent replies, duplicate `event_id`, duplicate button clicks, unauthorized users, and fail-loud `/add-job`).

## 5. Dual-Transport Runtime, CLI Commands & Final Verification

- [ ] 5.1 Implement `src/job_agent/slack/app.py` assembling the `slack_bolt.App` and providing both `run_socket_mode(...)` and `create_http_app(...)` (FastAPI + `SlackRequestHandler` + `GET /healthz`).
- [ ] 5.2 Extend `src/job_agent/cli.py` with `job-agent slack serve [--mode socket_mode|http]` and `job-agent draft --notify-slack`, and add CLI tests.
- [ ] 5.3 Update `README.md` with Slack App setup (required Bot Token Scopes, Socket Mode vs. HTTP mode, and CLI commands) and extend `pyproject.toml` `mutmut` targets to include `src/job_agent/slack/config.py` and `src/job_agent/slack/blocks.py`.
- [ ] 5.4 Run full `.venv/bin/pytest -v`, `.venv/bin/mutmut run`, and verify zero drift with `docs/INTENT.md`.
