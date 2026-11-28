## Why

`opencode-and-tailoring-graph` delivered the full channel-agnostic Stage 1 fit scorer, Typst PDF renderer, two-pass deterministic + `blader/humanizer` auditor, SQLite-checkpointed LangGraph HITL workflow, and local CLI review harness. However, reviewing drafts, brainstorming revisions, and approving applications currently requires running terminal commands manually.

Per `docs/INTENT.md`, the daily co-pilot experience lives in Slack: each drafted role opens its own dedicated thread in `#job-drafts` with a concise brief, fit breakdown, major gaps, direct application link, and compiled CV + Cover Letter PDFs, supporting open conversational ideation without forced rewrites, one-shot `re-iterate` regeneration, and explicit `[Approve]` / `[Dismiss]` completion. Because Slack PDF delivery also serves as the final document archive (no Google Drive), approving a role must record the exact Slack file IDs so future interview-invite sync can re-surface the exact submitted PDFs.

## What Changes

- **Slack Configuration & Secrets Hygiene (`config/slack.example.yaml`, `SlackConfig`):**
  - Add a Pydantic v2 `SlackConfig` schema and YAML loader (`load_slack_config`) specifying non-secret channel routing (`drafts_channel_id` for `#job-drafts`, optional `profile_updates_channel_id` for `#profile-updates`, optional `job_updates_channel_id` for `#job-updates`), transport mode (`socket_mode` for local dev vs. `http` for Cloud Run), `allowed_user_ids` (single-user guard so stray workspace messages/bots are ignored), and env-var names for secrets (`bot_token_env`, `app_token_env`, `signing_secret_env`).
  - Document `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET` in `.env.example` (never stored in YAML).
- **Channel-Agnostic Slack Bolt Adapter (`src/job_agent/slack/`):**
  - Build a `slack-bolt` application behind an injectable `SlackClient` protocol so all Block Kit formatting, event routing, file uploads, and concurrency guards are 100% unit-testable offline.
  - Support **dual transport** with identical handlers: `SocketModeHandler` for zero-tunnel local execution and a FastAPI/Starlette HTTP adapter (`POST /slack/events`, `POST /slack/interactions`) for future GCP Cloud Run deployment.
  - Enforce Slack's **3-second acknowledgment budget** from day one: ack events/actions immediately and execute LangGraph + Typst work on a background worker with a **per-`slack_thread_ts` lock** so rapid back-to-back replies cannot race the SQLite checkpointer.
- **`#job-drafts` Thread-Per-Job HITL Loop:**
  - Post each newly drafted job (`Pending_Review`) as a structured Block Kit parent card in `#job-drafts` showing title, company, location, work mode, language (`da`/`en`), fit score & breakdown, major gaps (if any), `missing_posted_at` warning (if set), remaining audit/overflow warnings (if any), direct `apply_url` link button, and `[Approve]` / `[Dismiss]` action buttons.
  - Upload the compiled CV and Cover Letter PDFs directly into that job's thread via Slack's `files_upload_v2` API and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` on the SQLite `jobs` row.
  - Route replies in a tracked job thread (`slack_thread_ts` → `job_id` + `langgraph_thread_id`) directly into `TailoringWorkflowRunner.resume_review()`:
    - `CHAT` replies post the conversational ideation response in-thread **without** re-uploading PDFs.
    - `REITERATE` replies post `"Workshopping now..."` in-thread via `status_callback`, run `Planner -> Writer -> Auditors -> Compiler`, upload the newly compiled PDFs to the same thread, and update `slack_cv_file_id` / `slack_cover_letter_file_id` to the latest revision.
  - Handle Block Kit `[Approve]` and `[Dismiss]` button clicks by resuming the graph with `{"action": "approve"}` / `{"action": "dismiss"}`, updating the parent Block Kit card to replace the action buttons with a final status badge (`Approved — Ready to Submit` or `Dismissed — Rejected`), and posting a confirmation reply in-thread.
- **Slack Manual Job Drop (`/add-job`):**
  - Add a `/add-job <url>` slash command (or pasting raw JD text via `/add-job`) reusing `submit_manual_job` + Stage 1 scoring + Stage 2 drafting so ad-hoc roles found on mobile or desktop go straight into a `#job-drafts` thread. If the URL is auth-gated, blocked, or unparseable, fail loudly with an ephemeral explanation recommending raw JD text.
- **CLI & State Store Updates:**
  - Extend `JobRepository` with `slack_cv_file_id` and `slack_cover_letter_file_id` columns (auto-migrated cleanly on existing SQLite DBs via `ALTER TABLE` if absent) and `get_job_by_slack_thread_ts(thread_ts)`.
  - Extend `src/job_agent/cli.py` with `job-agent slack serve` (runs Socket Mode locally or HTTP server with `--mode http`) and `job-agent draft --notify-slack` (drains up to `daily_draft_limit` queued jobs and opens `#job-drafts` threads for each).

## Capabilities

### New Capabilities
- `slack-copilot-loop`: Dual-transport (`socket_mode` / `http`) Slack Bolt integration for `#job-drafts` thread-per-job review cards, PDF uploads (`files_upload_v2`), 3-second ack + per-thread locking, `"Workshopping now..."` progress feedback, conversational ideation and one-shot `re-iterate` routing, Block Kit `[Approve]` / `[Dismiss]` finalization with parent-card state updates, and fail-loud `/add-job` manual submission.

### Modified Capabilities
- `domain-schemas`: Add `SlackConfig` Pydantic v2 schema and `load_slack_config` YAML loader (`config/slack.yaml`) validating channel IDs, transport mode, `allowed_user_ids`, and secret env-var names.
- `local-state-store`: Add `slack_cv_file_id` and `slack_cover_letter_file_id` persistence (with non-destructive migration for existing SQLite databases), `get_job_by_slack_thread_ts(thread_ts)` lookup, and CLI commands `job-agent slack serve` and `job-agent draft --notify-slack`.

## Impact

- **Dependencies (`pyproject.toml` + `uv.lock`):** Add `slack-bolt`, `slack-sdk`, and (optional/lightweight) `fastapi` + `uvicorn` for the Cloud Run HTTP transport adapter.
- **Codebase (`src/job_agent/`):**
  - Updated: `storage/repository.py`, `cli.py`, `.env.example`, `README.md`.
  - New modules: `slack/config.py` (`SlackConfig`), `slack/blocks.py` (Block Kit card builders & finalized-state renderers), `slack/client.py` (injectable Slack gateway protocol + `slack_sdk.WebClient` wrapper), `slack/handlers.py` (event, action, and `/add-job` command handlers with per-thread locking), `slack/app.py` (Socket Mode & HTTP entrypoints), and `config/slack.example.yaml`.
- **Testing:** Offline unit and integration tests mocking `SlackClient` + `StructuredLLMClient` covering card formatting, PDF upload + file ID persistence, thread reply `CHAT` vs. `REITERATE` routing, `"Workshopping now..."` status emission, concurrent reply serialization, `[Approve]` / `[Dismiss]` idempotency, unauthorized-user filtering, and fail-loud `/add-job` handling. Extend `mutmut` coverage to `src/job_agent/slack/blocks.py` and `src/job_agent/slack/config.py`.
