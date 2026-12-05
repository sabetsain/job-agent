## Context

`job-agent` now has an end-to-end local pipeline (`ingest` → `score` → `draft` → `review`) backed by SQLite (`JobRepository` + `SqliteSaver`) and a channel-agnostic LangGraph HITL workflow (`TailoringWorkflowRunner`). The `jobs` table already reserves `slack_thread_ts` and `langgraph_thread_id`, and `TailoringWorkflowRunner` already accepts a `status_callback: Callable[[str], None]` for `"Workshopping now..."` notifications and resumes on either free-form text or `{"action": "approve" | "dismiss"}`.

The next step is building the Slack co-pilot interface (`#job-drafts`) so daily review, ideation, re-iteration, PDF delivery, and approval happen naturally in Slack — running cleanly on a developer laptop today while remaining portable to GCP Cloud Run later.

## Goals / Non-Goals

**Goals:**
- Provide a `slack-bolt` adapter that runs in **Socket Mode** for local runs (`job-agent slack serve`) and switches to **HTTP Events API** (`--mode http`, served over HTTPS via Cloud Run's managed TLS termination) for cloud hosting without changing handler logic.
- Post each drafted `Pending_Review` job to `#job-drafts` as a concise Block Kit parent card (including a concise **job summary**, fit breakdown, major gaps, warnings, direct `apply_url`, and `[Approve]` / `[Dismiss]` buttons) with the compiled CV and Cover Letter PDFs uploaded into that thread.
- Bind `slack_thread_ts` ↔ `langgraph_thread_id` in SQLite and persist the latest uploaded `slack_cv_file_id` and `slack_cover_letter_file_id` so the exact approved PDFs are permanently tracked in Slack (no Google Drive).
- Route `#job-drafts` thread replies into `TailoringWorkflowRunner.resume_review()` with immediate (<3s) Slack acks, fail-loud error reporting if ack/worker execution fails, per-thread locking to prevent SQLite checkpointer races, `"Workshopping now..."` thread updates on `REITERATE`, and zero PDF regeneration on `CHAT`.
- Update the parent Block Kit card on `[Approve]` / `[Dismiss]` to remove/disable action buttons and display the final status (`Ready_to_Submit` / `Rejected`) idempotently.
- Support deterministic, fail-loud ad-hoc job drops from Slack via `/add-job` (dropping and explaining why if pre-filtered or scored out).
- Provide a single manual daily CLI runner (`job-agent run --notify-slack`) — plus `job-agent draft --notify-slack` — that future cron / Cloud Scheduler jobs invoke directly, automatically recovering any unposted `Pending_Review` jobs (`slack_thread_ts IS NULL`).
- Keep all Slack logic 100% unit-testable offline via an injectable `SlackClient` protocol.

**Non-Goals:**
- Sunday weekly profile check-in workflow in `#profile-updates` (deferred to `weekly-profile-checkin`; this change only reserves the optional `profile_updates_channel_id` field in `SlackConfig`).
- Gmail inbox polling, Google Calendar interview sync, and `#job-updates` interview-prep notifications (deferred to a follow-up change; this change stores `slack_cv_file_id` / `slack_cover_letter_file_id` so that future workflow can re-share the exact submitted PDFs).
- Google Sheets tracker sync or GCP Cloud Run / Terraform deployment scripts.
- Complex distributed retry/failsafe infrastructure (failures must fail loudly and leave tasks cleanly restartable).
- Multi-user workspace support (single-user personal co-pilot guarded by `allowed_user_ids`).

## Decisions

### 1. Dual-Transport `slack-bolt` Architecture (Socket Mode for Local Runs, HTTPS via Cloud Run for Cloud Hosting)
- **Decision:** Build all Slack handlers using `slack_bolt.App` (with `process_before_response` awareness) and separate transport startup cleanly in `src/job_agent/slack/app.py`:
  - `mode: "socket_mode"` (default — **for local runs**): starts `SocketModeHandler(bolt_app, app_token)` over an outbound WebSocket from your machine to Slack. Requires zero public URL, no TLS cert, and no ngrok.
  - `mode: "http"` (**for cloud hosting**): mounts `SlackRequestHandler(bolt_app)` on a lightweight FastAPI app exposing `POST /slack/events`, `POST /slack/interactions`, `POST /slack/commands`, and `GET /healthz`. On GCP Cloud Run, Cloud Run terminates HTTPS at the edge and forwards verified Slack requests to the container over HTTP.
- **Rationale:** Same handlers, zero code duplication, instant local ergonomics today, and a clean HTTPS-ready container entrypoint when hosted in the cloud.

### 2. Immediate 3-Second Ack, Fail-Loud Behavior & Per-Thread Execution Lock
- **Decision:** Every interactive handler (thread reply, `[Approve]`/`[Dismiss]` button, `/add-job`) deterministically calls `ack()` immediately (milliseconds, before any LLM or Typst work) and dispatches graph/Typst execution to a background worker thread (`concurrent.futures.ThreadPoolExecutor`) guarded by a per-`slack_thread_ts` lock (`threading.Lock` keyed by `thread_ts`, always released in a `finally:` block).
  - **When 3 seconds is exceeded or an error occurs (fail loudly, no complex failsafe):**
    - Because `ack()` runs before any heavy work, it only misses the 3-second window under genuine process overload, cold-start stalls, or network failure. No retry/queue failsafe is built for now; instead, the handler logs a clear structured error (`event_id`, `job_id`, `thread_ts`, exception/latency) and, whenever Slack is reachable, posts a visible error reply in-thread (or ephemerally for slash commands) stating that the action failed and can be retried cleanly.
    - If a background worker raises an exception during drafting, ideation, or re-iteration, it catches and logs the error, releases the per-thread lock, and posts a loud error message in-thread explaining what failed rather than failing silently.
  - If a second message arrives in the same thread while a graph turn is actively running, reply in-thread `"Still working on your previous message in this thread — please wait a moment."` rather than racing `SqliteSaver`.
- **Alternatives Considered:** Synchronous handling inside the Slack event callback (violates Slack's 3-second timeout and causes Slack to retry events, triggering duplicate LLM calls); building a Cloud Tasks/PubSub failsafe queue now (unnecessary complexity for local-first v1).
- **Rationale:** Keeps the ack path trivial, surfaces any timeout or worker failure loudly to the user, and protects SQLite checkpoint integrity under rapid replies.

### 3. Realistic Loop Prevention & Clean Restart of Unfinished Tasks
- **Decision:** Guard strictly against realistic Slack failure modes without over-engineering:
  - **Breaking infinite loops:** Ignore all `message` events where `bot_id` is set or `subtype` is not `None` (prevents the bot from ever responding to its own messages, `"Workshopping now..."` updates, or PDF uploads), ignore channels other than `config.drafts_channel_id`, ignore non-thread messages (`thread_ts` missing), and enforce `config.allowed_user_ids` when configured.
  - **Clean restart of unfinished tasks:**
    - Bounded in-memory `event_id` deduplication absorbs Slack HTTP retries for *in-flight or succeeded* events, **and removes `event_id` on worker failure** so a failed or interrupted task is never permanently suppressed when retried.
    - Per-thread locks are always released in `finally:` blocks and reset cleanly on process restart. Because LangGraph `SqliteSaver` only commits checkpoints on completed node boundaries, an interrupted turn leaves the last valid checkpoint intact so the user can simply re-send their message (or re-run `job-agent draft --notify-slack` / `job-agent run --notify-slack`, which automatically picks up any `Pending_Review` job with `slack_thread_ts IS NULL`).
- **Rationale:** Eliminates infinite bot-echo loops and guarantees crashed or half-finished tasks can be restarted cleanly with no stuck state.

### 4. Parent Card Layout (with Job Summary), PDF Uploads (`files_upload_v2`), and Finalized Button State
- **Decision:**
  - **Parent message in `#job-drafts`:** Concise Block Kit card containing:
    1. Header: `{company} — {title}`
    2. Metadata context: `{location} · {work_mode} · {language.upper()} · Fit: {fit_score}/10`
    3. **Job Summary:** A concise 2–3 sentence summary of the role itself (what the team/role does, core responsibilities, and primary stack) — generated by the Planner node via a `job_summary: str` field on `TailoringPlan` (zero extra LLM calls), with a deterministic fallback to a clean truncated excerpt of `posting.description` if absent.
    4. **Fit Summary & Major Gaps:** Concise fit breakdown (direct + transferable matches, rationale) and explicit list of major unaddressed gaps (or `"No major gaps flagged"`), plus warning banners for `missing_posted_at` and any `remaining_warnings` from the 2-pass auditor/compiler.
    5. Actions block: `[Apply ↗]` URL button (`apply_url`), `[Approve]` primary button (`action_id="job_approve"`, `value=job_id`), and `[Dismiss]` danger button (`action_id="job_dismiss"`, `value=job_id`).
  - **PDF uploads in-thread:** Upload `cv_pdf_path` and `cover_letter_pdf_path` to the parent message's `thread_ts` using Slack's `files_upload_v2` (replacing deprecated `files.upload`). Capture the returned Slack file IDs (`slack_cv_file_id`, `slack_cover_letter_file_id`) and persist them on the `jobs` row alongside `slack_thread_ts`.
  - **On `REITERATE`:** `status_callback` posts `"Workshopping now..."` in-thread; once re-compiled, upload the updated CV + Cover Letter PDFs to the same thread, post any updated reply/warnings, and update `slack_cv_file_id` / `slack_cover_letter_file_id` to point to the latest revision.
  - **On `[Approve]` / `[Dismiss]`:** Call `resume_review(thread_id, {"action": "approve" | "dismiss"})`, then call `chat_update` on the parent message to replace the `[Approve]` / `[Dismiss]` buttons with a static status badge (`✅ Approved (Ready to Submit)` or `❌ Dismissed (Rejected)`) while keeping the `[Apply ↗]` link intact, and post a short confirmation in-thread. If clicked again on an already-finalized job, treat as a no-op with an ephemeral note.
- **Rationale:** Gives immediate context on both the job itself and why it fits, preserves the exact approved PDFs in Slack without Google Drive, and prevents accidental double-finalization.

### 5. Deterministic Manual Job Drop in Slack (`/add-job`) — Drop & Explain on Score-Out
- **Decision:** Expose `/add-job <url-or-text>` in Slack with a **100% deterministic Python orchestration flow** (no agent decides whether to ack, pre-filter, or score):
  1. Deterministically call `ack()` immediately and send an ephemeral `"Adding and evaluating job..."` message.
  2. Deterministically run `submit_manual_job(...)` (URL fetch/parse + deterministic pre-filter from `src/job_agent/pipeline.py`). If `ManualDropError` is raised (auth wall, CAPTCHA, timeout, unparseable HTML), fail loudly with an ephemeral explanation recommending raw JD text without inserting a row into SQLite.
  3. If pre-filtered out (`PreFiltered_Out`), **drop it** (do not draft) and reply ephemerally with the exact `rejection_reason`.
  4. Deterministically run Stage 1 fit scoring on the job. If it is scored out (`Scored_Out`), **drop it** (do not draft, no override button) and reply ephemerally with the fit score, tier threshold, and exact rejection/gap explanation.
  5. Only if it passes into `Queued_For_Drafting` does the handler invoke the Stage 2 LangGraph tailoring agent, draft the CV + Cover Letter, and immediately publish a `#job-drafts` review thread.
- **Rationale:** Keeps control flow deterministic and predictable, aligns with `docs/INTENT.md` ("put it through the exact same evaluation and tailoring workflow... fails loudly and explains why"), and avoids cluttering `#job-drafts` with poor-fit roles.

### 6. Manual-First Daily Runner (`job-agent run --notify-slack`) Reused by Cron + Crash Recovery
- **Decision:** Provide `job-agent run --notify-slack` (executing the full daily cycle: `ingest` → `score` → `draft --notify-slack`) alongside `job-agent draft --notify-slack`:
  - You run it manually first from the terminal while validating the workflow; later, local cron or GCP Cloud Scheduler invokes that exact same CLI command with zero separate scheduler code.
  - Whenever `draft --notify-slack` or `run --notify-slack` executes, it also queries `list_unposted_review_jobs()` (`status = Pending_Review` and `slack_thread_ts IS NULL`) and publishes any previously drafted jobs whose Slack posting was interrupted, ensuring clean recovery after crashes.
- **Rationale:** Single entrypoint for both manual runs and scheduled runs, plus automatic recovery of unfinished Slack publishes.

### 7. Non-Destructive SQLite Schema Evolution
- **Decision:** Add two nullable TEXT columns (`slack_cv_file_id`, `slack_cover_letter_file_id`) to `jobs` in `JobRepository`:
  - Included in `CREATE TABLE IF NOT EXISTS jobs (...)` for fresh databases.
  - On `JobRepository.__init__`, inspect `PRAGMA table_info(jobs)` and run `ALTER TABLE jobs ADD COLUMN ...` if either column is absent, so existing `data/job_agent.db` files upgrade seamlessly with zero data loss.
  - Add `get_job_by_slack_thread_ts(thread_ts: str) -> StoredJob | None` and `list_unposted_review_jobs() -> list[StoredJob]`.

## Risks / Trade-offs

- **[Risk] Slack `files_upload_v2` requires `files:write` scope and channel membership** → Mitigation: Document the exact Slack App manifest / required Bot Token Scopes (`chat:write`, `files:write`, `channels:history`, `groups:history`, `commands`, `app_mentions:read`) in `README.md` and fail loudly at startup if bot auth (`auth.test`) fails.
- **[Risk] Long-running `REITERATE` cycles (15–45s) on Cloud Run HTTP mode** → Mitigation: Cloud Run's HTTP request handler returns `200 OK` within 3 seconds while background work runs; when deploying to Cloud Run later, enable `--no-cpu-throttling` so background threads aren't throttled after the HTTP response returns, and fail loudly in-thread if a worker crashes.
- **[Risk] Single-process in-memory per-thread lock does not span multiple replicas** → Mitigation: Single-user personal co-pilot runs locally in Socket Mode or with `max_instances=1` on Cloud Run; Postgres advisory locks can replace the in-memory lock if multi-instance scaling is ever needed.

## Migration Plan

1. Add `slack-bolt`, `slack-sdk`, `fastapi`, and `uvicorn` to `pyproject.toml` and `uv.lock`.
2. Add `config/slack.example.yaml` and update `.env.example` with `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, and `SLACK_SIGNING_SECRET`.
3. Add `job_summary: str` to `TailoringPlan` (and `prompts/planner.md`) with a deterministic `posting.description` fallback.
4. Add `slack_cv_file_id` and `slack_cover_letter_file_id` auto-migration in `JobRepository` (safe for existing `data/job_agent.db`).
5. Implement `src/job_agent/slack/` and `job-agent run --notify-slack` / `draft --notify-slack` / `slack serve` with offline unit/integration tests and `mutmut` coverage on `config.py` and `blocks.py`.
6. Verify end-to-end in a personal Slack workspace using local Socket Mode (`job-agent slack serve` + `job-agent run --notify-slack`).
