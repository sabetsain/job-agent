## Why

`opencode-and-tailoring-graph` delivered the full channel-agnostic Stage 1 fit scorer, Typst PDF renderer, two-pass deterministic + `blader/humanizer` auditor, SQLite-checkpointed LangGraph HITL workflow, and local CLI review harness. However, reviewing drafts, brainstorming revisions, and approving applications currently requires running terminal commands manually.

Per `docs/INTENT.md`, the daily co-pilot experience lives in Slack: each drafted role opens its own dedicated thread in `#job-drafts` with a concise job summary, fit breakdown, major gaps, direct application link, and compiled CV + Cover Letter PDFs, supporting open conversational ideation without forced rewrites, one-shot `re-iterate` regeneration, and explicit `[Approve]` / `[Dismiss]` completion. Because Slack PDF delivery also serves as the final document archive (no Google Drive), approving a role must record the exact Slack file IDs so future interview-invite sync can re-surface the exact submitted PDFs.

## What Changes

- **Slack Configuration & Secrets Hygiene (`config/slack.example.yaml`, `SlackConfig`):**
  - Add a Pydantic v2 `SlackConfig` schema and YAML loader (`load_slack_config`) specifying non-secret channel routing (`drafts_channel_id` for `#job-drafts`, optional `profile_updates_channel_id` for `#profile-updates`, optional `job_updates_channel_id` for `#job-updates`), transport mode (`socket_mode` for local runs vs. `http` behind Cloud Run HTTPS for cloud hosting), `allowed_user_ids` (single-user guard), and env-var names for secrets (`bot_token_env`, `app_token_env`, `signing_secret_env`).
  - Document `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET` in `.env.example` (never stored in YAML).
- **Channel-Agnostic Slack Bolt Adapter (`src/job_agent/slack/`):**
  - Build a `slack-bolt` application behind an injectable `SlackClient` protocol so all Block Kit formatting, event routing, file uploads, and concurrency guards are 100% unit-testable offline.
  - Support **dual transport** with identical handlers: `SocketModeHandler` for zero-tunnel local runs and a FastAPI/Starlette HTTP adapter (`POST /slack/events`, `POST /slack/interactions`, `POST /slack/commands`, `GET /healthz`) for cloud hosting behind Cloud Run HTTPS.
  - Deterministically acknowledge Slack within 3 seconds (`ack()`) and dispatch LangGraph + Typst work to a background worker guarded by a per-`slack_thread_ts` lock. If acknowledgment or worker execution fails, **fail loudly** (structured error log + user-visible error message in-thread/ephemerally) and release locks/dedupe entries so unfinished tasks can be restarted cleanly.
  - Break realistic infinite loops by ignoring bot/subtype messages and untracked channels/messages.
- **`#job-drafts` Thread-Per-Job HITL Loop:**
  - Extend `TailoringPlan` (and `prompts/planner.md`) with a concise `job_summary` field (with deterministic `posting.description` fallback) so each `#job-drafts` parent Block Kit card displays a **Job Summary** alongside title, company, location, work mode, language (`da`/`en`), **Fit Summary**, major gaps (if any), `missing_posted_at` warning (if set), remaining audit/overflow warnings (if any), direct `apply_url` link button, and `[Approve]` / `[Dismiss]` action buttons.
  - Upload the compiled CV and Cover Letter PDFs directly into that job's thread via Slack's `files_upload_v2` API and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` on the SQLite `jobs` row.
  - Route replies in a tracked job thread (`slack_thread_ts` → `job_id` + `langgraph_thread_id`) directly into `TailoringWorkflowRunner.resume_review()`:
    - `CHAT` replies post the conversational ideation response in-thread **without** re-uploading PDFs.
    - `REITERATE` replies post `"Workshopping now..."` in-thread via `status_callback`, run `Planner -> Writer -> Auditors -> Compiler`, upload the newly compiled PDFs to the same thread, and update `slack_cv_file_id` / `slack_cover_letter_file_id` to the latest revision.
  - Handle Block Kit `[Approve]` and `[Dismiss]` button clicks by resuming the graph with `{"action": "approve"}` / `{"action": "dismiss"}`, updating the parent Block Kit card to replace the action buttons with a final status badge (`Approved — Ready to Submit` or `Dismissed — Rejected`), and posting a confirmation reply in-thread.
- **Deterministic Slack Manual Job Drop (`/add-job`):**
  - Add a `/add-job <url-or-text>` slash command orchestrated deterministically in Python: immediate ephemeral `"Adding and evaluating job..."` ack → `submit_manual_job` (failing loudly ephemerally on `ManualDropError`) → Stage 1 fit scoring (if pre-filtered or scored out, **drop it and reply ephemerally explaining why** — no override button) → only if `Queued_For_Drafting`, invoke the tailoring graph and publish a `#job-drafts` thread.
- **Manual-First Daily Runner, Crash Recovery & State Store Updates:**
  - Extend `JobRepository` with `slack_cv_file_id` and `slack_cover_letter_file_id` columns (non-destructive `ALTER TABLE` migration for existing SQLite DBs), `get_job_by_slack_thread_ts(thread_ts)`, and `list_unposted_review_jobs()`.
  - Extend `src/job_agent/cli.py` with `job-agent slack serve`, `job-agent draft --notify-slack`, and `job-agent run --notify-slack` (the manual daily entrypoint `ingest -> score -> draft --notify-slack` that future cron / Cloud Scheduler jobs invoke directly, also recovering any previously drafted `Pending_Review` jobs with `slack_thread_ts IS NULL`).

## Capabilities

### New Capabilities
- `slack-copilot-loop`: Dual-transport (`socket_mode` for local runs / `http` behind Cloud Run HTTPS) Slack Bolt integration for `#job-drafts` thread-per-job review cards (with job summary + fit summary), PDF uploads (`files_upload_v2`), deterministic 3-second ack + fail-loud worker errors + per-thread locking, realistic loop prevention & clean task restart, `"Workshopping now..."` progress feedback, conversational ideation and one-shot `re-iterate` routing, Block Kit `[Approve]` / `[Dismiss]` finalization with parent-card state updates, and deterministic fail-loud `/add-job` manual submission (dropping and explaining on score-out).

### Modified Capabilities
- `domain-schemas`: Add `SlackConfig` Pydantic v2 schema and `load_slack_config` YAML loader (`config/slack.yaml`) validating channel IDs, transport mode, `allowed_user_ids`, and secret env-var names.
- `local-state-store`: Add `slack_cv_file_id` and `slack_cover_letter_file_id` persistence (with non-destructive migration for existing SQLite databases), `get_job_by_slack_thread_ts(thread_ts)`, `list_unposted_review_jobs()`, and CLI commands `job-agent slack serve`, `job-agent draft --notify-slack`, and `job-agent run --notify-slack`.

## Impact

- **Dependencies (`pyproject.toml` + `uv.lock`):** Add `slack-bolt`, `slack-sdk`, `fastapi`, and `uvicorn`.
- **Codebase (`src/job_agent/`):**
  - Updated: `graph/state.py`, `prompts/planner.md`, `graph/nodes.py`, `storage/repository.py`, `cli.py`, `.env.example`, `README.md`.
  - New modules: `slack/config.py` (`SlackConfig`), `slack/blocks.py` (Block Kit card builders & finalized-state renderers), `slack/client.py` (injectable Slack gateway protocol + `slack_sdk.WebClient` wrapper), `slack/publisher.py`, `slack/handlers.py` (event, action, and `/add-job` command handlers with per-thread locking and fail-loud error handling), `slack/app.py` (Socket Mode & HTTP entrypoints), and `config/slack.example.yaml`.
- **Testing:** Offline unit and integration tests mocking `SlackClient` + `StructuredLLMClient` covering job summary + card formatting, PDF upload + file ID persistence, thread reply `CHAT` vs. `REITERATE` routing, `"Workshopping now..."` status emission, concurrent reply serialization, fail-loud worker errors & clean restart after failure, `[Approve]` / `[Dismiss]` idempotency, bot/unauthorized-user loop prevention, deterministic `/add-job` drop-and-explain behavior, and unposted `Pending_Review` recovery. Extend `mutmut` coverage to `src/job_agent/slack/blocks.py` and `src/job_agent/slack/config.py`.
