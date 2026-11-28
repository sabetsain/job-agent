## Context

`job-agent` now has an end-to-end local pipeline (`ingest` → `score` → `draft` → `review`) backed by SQLite (`JobRepository` + `SqliteSaver`) and a channel-agnostic LangGraph HITL workflow (`TailoringWorkflowRunner`). The `jobs` table already reserves `slack_thread_ts` and `langgraph_thread_id`, and `TailoringWorkflowRunner` already accepts a `status_callback: Callable[[str], None]` for `"Workshopping now..."` notifications and resumes on either free-form text or `{"action": "approve" | "dismiss"}`.

The next step is building the Slack co-pilot interface (`#job-drafts`) so daily review, ideation, re-iteration, PDF delivery, and approval happen naturally in Slack — running cleanly on a developer laptop today while remaining portable to GCP Cloud Run later.

## Goals / Non-Goals

**Goals:**
- Provide a `slack-bolt` adapter that runs in **Socket Mode** locally (`job-agent slack serve`) and can switch to **HTTP Events API** (`--mode http`) on GCP Cloud Run without changing handler logic.
- Post each drafted `Pending_Review` job to `#job-drafts` as a concise Block Kit parent card (brief, fit breakdown, major gaps, warnings, direct `apply_url`, `[Approve]` / `[Dismiss]` buttons) with the compiled CV and Cover Letter PDFs uploaded into that thread.
- Bind `slack_thread_ts` ↔ `langgraph_thread_id` in SQLite and persist the latest uploaded `slack_cv_file_id` and `slack_cover_letter_file_id` so the exact approved PDFs are permanently tracked in Slack (no Google Drive).
- Route `#job-drafts` thread replies into `TailoringWorkflowRunner.resume_review()` with immediate (<3s) Slack acks, per-thread locking to prevent SQLite checkpointer races, `"Workshopping now..."` thread updates on `REITERATE`, and zero PDF regeneration on `CHAT`.
- Update the parent Block Kit card on `[Approve]` / `[Dismiss]` to remove/disable action buttons and display the final status (`Ready_to_Submit` / `Rejected`) idempotently.
- Support fail-loud ad-hoc job drops from Slack via `/add-job`.
- Keep all Slack logic 100% unit-testable offline via an injectable `SlackClient` protocol.

**Non-Goals:**
- Sunday weekly profile check-in workflow in `#profile-updates` (deferred to `weekly-profile-checkin`; this change only reserves the optional `profile_updates_channel_id` field in `SlackConfig`).
- Gmail inbox polling, Google Calendar interview sync, and `#job-updates` interview-prep notifications (deferred to a follow-up change; this change stores `slack_cv_file_id` / `slack_cover_letter_file_id` so that future workflow can re-share the exact submitted PDFs).
- Google Sheets tracker sync or GCP Cloud Run / Terraform deployment scripts.
- Multi-user workspace support (single-user personal co-pilot guarded by `allowed_user_ids`).

## Decisions

### 1. Dual-Transport `slack-bolt` Architecture (Socket Mode Local, HTTP for Cloud Run)
- **Decision:** Build all Slack handlers using `slack_bolt.App` (with `process_before_response` awareness) and separate transport startup cleanly in `src/job_agent/slack/app.py`:
  - `mode: "socket_mode"` (default): starts `SocketModeHandler(bolt_app, app_token)` — zero public URL or ngrok required for local development.
  - `mode: "http"`: mounts `SlackRequestHandler(bolt_app)` on a lightweight FastAPI app exposing `POST /slack/events`, `POST /slack/interactions`, `POST /slack/commands`, and `GET /healthz`.
- **Rationale:** Same handlers, zero code duplication, instant local ergonomics today, and a clean container entrypoint for Cloud Run later.

### 2. Immediate 3-Second Ack + Per-Thread Execution Lock
- **Decision:** Every interactive handler (thread reply, `[Approve]`/`[Dismiss]` button, `/add-job`) MUST acknowledge Slack within 3 seconds (`ack()`) and dispatch graph/Typst work to a background worker thread (`concurrent.futures.ThreadPoolExecutor`) guarded by a per-`slack_thread_ts` lock (`threading.Lock` keyed by `thread_ts`).
  - If a second message arrives in the same thread while a graph turn is actively running, reply ephemerally (or in-thread) `"Still working on your previous message in this thread — please wait a moment."` rather than racing `SqliteSaver`.
- **Alternatives Considered:** Synchronous handling inside the Slack event callback (violates Slack's 3-second timeout and causes Slack to retry events, triggering duplicate LLM calls!).
- **Rationale:** Prevents Slack retry storms and protects SQLite checkpoint integrity under rapid user replies.

### 3. Event Deduplication & Bot/User Filtering
- **Decision:** Ignore all messages where:
  - `bot_id` is set or `subtype` is not `None` (prevents infinite bot-reply loops and ignores file-share/message-changed noise),
  - `channel != config.drafts_channel_id` or `thread_ts` is missing (only replies inside tracked `#job-drafts` job threads are routed to `resume_review`),
  - `config.allowed_user_ids` is non-empty and `user not in config.allowed_user_ids`,
  - `event_id` has already been processed (bounded in-memory LRU cache) to absorb any Slack HTTP retry cleanly.
- **Rationale:** Deterministic guardrails against infinite loops, accidental workspace chatter, and duplicate LLM invocations on Slack retries.

### 4. Parent Card Layout, PDF Uploads (`files_upload_v2`), and Finalized Button State
- **Decision:**
  - **Parent message in `#job-drafts`:** Concise Block Kit card containing:
    1. Header: `{company} — {title}`
    2. Metadata context: `{location} · {work_mode} · {language.upper()} · Fit: {fit_score}/10`
    3. Fit summary & major gaps section (explicitly listing major unaddressed gaps, or `"No major gaps flagged"`), plus warning banners for `missing_posted_at` and any `remaining_warnings` from the 2-pass auditor/compiler.
    4. Actions block: `[Apply ↗]` URL button (`apply_url`), `[Approve]` primary button (`action_id="job_approve"`, `value=job_id`), and `[Dismiss]` danger button (`action_id="job_dismiss"`, `value=job_id`).
  - **PDF uploads in-thread:** Upload `cv_pdf_path` and `cover_letter_pdf_path` to the parent message's `thread_ts` using Slack's `files_upload_v2` (replacing deprecated `files.upload`). Capture the returned Slack file IDs (`slack_cv_file_id`, `slack_cover_letter_file_id`) and persist them on the `jobs` row alongside `slack_thread_ts`.
  - **On `REITERATE`:** `status_callback` posts `"Workshopping now..."` in-thread; once re-compiled, upload the updated CV + Cover Letter PDFs to the same thread, post any updated warnings/summary, and update `slack_cv_file_id` / `slack_cover_letter_file_id` to point to the latest revision.
  - **On `[Approve]` / `[Dismiss]`:** Call `resume_review(thread_id, {"action": "approve" | "dismiss"})`, then call `chat_update` on the parent message to replace the `[Approve]` / `[Dismiss]` buttons with a static status badge (`✅ Approved (Ready to Submit)` or `❌ Dismissed (Rejected)`) while keeping the `[Apply ↗]` link intact, and post a short confirmation in-thread. If clicked again on an already-finalized job, treat as a no-op with an ephemeral note.
- **Rationale:** Keeps `#job-drafts` scannable, preserves the exact approved PDFs in Slack without Google Drive, and prevents accidental double-finalization.

### 5. Manual Job Drop in Slack (`/add-job`)
- **Decision:** Expose `/add-job <url-or-text>` in Slack:
  - Ack immediately with an ephemeral `"Adding and evaluating job..."` message.
  - Run `submit_manual_job(...)` (reusing the exact fail-loud URL/text ingestion pipeline from `src/job_agent/pipeline.py`).
  - If `ManualDropError` is raised (auth wall, CAPTCHA, timeout, unparseable HTML), respond ephemerally with the clear failure reason and suggest pasting raw JD text.
  - If accepted as `Pending_Scoring`, run Stage 1 fit scoring; if it passes into `Queued_For_Drafting`, immediately draft it and open a `#job-drafts` thread (manual drops bypass waiting for tomorrow's daily batch!). If it is pre-filtered or scored out, report the exact reason ephemerally.
- **Rationale:** Matches `docs/INTENT.md` ("I can also drop in any role I come across myself... to put it through the exact same evaluation and tailoring workflow... fails loudly and explains why") directly from mobile or desktop Slack.

### 6. Non-Destructive SQLite Schema Evolution
- **Decision:** Add two nullable TEXT columns (`slack_cv_file_id`, `slack_cover_letter_file_id`) to `jobs` in `JobRepository`:
  - Included in `CREATE TABLE IF NOT EXISTS jobs (...)` for fresh databases.
  - On `JobRepository.__init__`, inspect `PRAGMA table_info(jobs)` and run `ALTER TABLE jobs ADD COLUMN ...` if either column is absent, so existing `data/job_agent.db` files upgrade seamlessly with zero data loss.
  - Add `get_job_by_slack_thread_ts(thread_ts: str) -> StoredJob | None` and `list_unposted_review_jobs()` (for `Pending_Review` rows with `slack_thread_ts IS NULL`, enabling clean recovery if posting to Slack was interrupted).

## Risks / Trade-offs

- **[Risk] Slack `files_upload_v2` requires `files:write` scope and channel membership** → Mitigation: Document the exact Slack App manifest / required Bot Token Scopes (`chat:write`, `files:write`, `channels:history`, `groups:history`, `commands`, `app_mentions:read`) in `README.md` and fail loudly at startup if bot auth (`auth.test`) fails.
- **[Risk] Long-running `REITERATE` cycles (15–45s) on Cloud Run HTTP mode** → Mitigation: Cloud Run's HTTP request handler returns `200 OK` within 3 seconds while background work runs; note in `design.md` that for Cloud Run deployment later, CPU throttling (`--no-cpu-throttling`) or Cloud Tasks dispatch should be enabled so background threads aren't throttled after the HTTP response returns.
- **[Risk] Single-process in-memory per-thread lock does not span multiple replicas** → Mitigation: Single-user personal co-pilot runs with `max_instances=1` (or Socket Mode locally), which is documented as an explicit assumption; Postgres advisory locks can replace the in-memory lock if multi-instance scaling is ever needed.

## Open Questions for Review

1. **Slash command vs. channel drop for manual jobs:** Do you prefer `/add-job <url>` (slash command, works from any channel with ephemeral errors) or pasting a URL/JD directly into `#job-drafts` (or a `#job-inbox` channel)?
2. **Manual drop scoring override:** When you manually `/add-job`, if Stage 1 scoring scores it out (e.g., 60% fit on a role you still want to try), should Slack stop and report the score, or offer a `[Draft Anyway]` button?
3. **Daily batch trigger:** Should `job-agent draft --notify-slack` (run by local cron / Cloud Scheduler) be the primary daily trigger, or would you also want a `/job-run` slash command in Slack to trigger `ingest -> score -> draft` on demand?
4. **Already-drafted `Pending_Review` jobs:** When `job-agent draft --notify-slack` runs, should it also post any previously drafted `Pending_Review` jobs that have `slack_thread_ts IS NULL`? (Proposed: yes, for clean crash recovery.)

## Migration Plan

1. Add `slack-bolt`, `slack-sdk`, `fastapi`, and `uvicorn` to `pyproject.toml` and `uv.lock`.
2. Add `config/slack.example.yaml` and update `.env.example` with `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET`.
3. Add `slack_cv_file_id` and `slack_cover_letter_file_id` auto-migration in `JobRepository` (safe for existing `data/job_agent.db`).
4. Implement `src/job_agent/slack/` with offline unit/integration tests and `mutmut` coverage on `config.py` and `blocks.py`.
5. Verify end-to-end in a personal Slack workspace using Socket Mode (`job-agent slack serve` + `job-agent draft --notify-slack`).
