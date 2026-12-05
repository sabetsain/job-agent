## ADDED Requirements

### Requirement: Dual-transport Slack Bolt application with deterministic 3-second ack, fail-loud errors, and clean task restart
The system SHALL implement the Slack co-pilot using `slack-bolt` behind an injectable `SlackClient` protocol so all handlers, Block Kit builders, and routing logic are unit-testable offline. The runtime SHALL support two transport modes sharing identical handlers:
- `socket_mode` (default — for local runs via `SocketModeHandler`, requiring no public URL or tunnel), and
- `http` (for cloud hosting via a FastAPI/Starlette HTTP adapter exposing `POST /slack/events`, `POST /slack/interactions`, `POST /slack/commands`, and `GET /healthz`, served over HTTPS via Cloud Run's managed TLS termination).
Every interactive event, button action, and slash command MUST deterministically call `ack()` immediately (before any LLM or Typst work) and dispatch graph/Typst work to a background worker guarded by a per-`slack_thread_ts` lock (always released in a `finally:` block).
If acknowledgment exceeds 3 seconds or fails, or if a background worker raises an exception, the system MUST **fail loudly** — logging a structured error (`event_id`, `job_id`, `thread_ts`, error details) and posting a clear user-visible error message in-thread (or ephemerally for slash commands) — without complex retry infrastructure.
To prevent realistic infinite loops while keeping unfinished tasks cleanly restartable:
- The handler MUST ignore messages with `bot_id` set, non-`None` `subtype`, channels other than `drafts_channel_id`, missing `thread_ts`, or users outside `allowed_user_ids`.
- Bounded `event_id` deduplication SHALL absorb Slack retries for active/succeeded events, and MUST evict `event_id` on failure so an interrupted or crashed task can be cleanly retried.

#### Scenario: Ignore bot messages, non-thread channel chatter, and unauthorized users to break infinite loops
- **WHEN** a Slack `message` event arrives with `bot_id` set, with a `subtype` (e.g., `file_share` or `message_changed`), without a `thread_ts`, in a channel other than `drafts_channel_id`, or from a user not in `allowed_user_ids`
- **THEN** the handler MUST ignore the event without invoking `TailoringWorkflowRunner` or making LLM calls

#### Scenario: Fail loudly and release lock when background worker errors so task can restart cleanly
- **WHEN** a background worker raises an exception while running `TailoringWorkflowRunner.resume_review()` for a tracked thread
- **THEN** the handler MUST log the structured error, release the per-thread lock, evict the failed `event_id` from the dedupe cache, and post a clear error message in-thread explaining that the turn failed and can be retried

#### Scenario: Deduplicate retried Slack event_ids for succeeded or in-flight events
- **WHEN** Slack delivers the same `event_id` twice while the first delivery is in-flight or succeeded
- **THEN** the handler MUST process it once and ignore the duplicate delivery

#### Scenario: Prevent concurrent graph execution on rapid replies in the same thread
- **WHEN** a user sends a second reply in a job thread while the first reply is still executing in `TailoringWorkflowRunner`
- **THEN** the handler MUST NOT invoke `resume_review` concurrently and SHALL notify the user in-thread to wait for the current turn to finish

### Requirement: Post drafted jobs to #job-drafts with Job Summary, Fit Summary, and in-thread PDF uploads
When a job reaches `Pending_Review` with `slack_thread_ts is None`, the Slack publisher SHALL post a Block Kit parent card in `drafts_channel_id` containing:
- company, title, location, work mode, and language (`da`/`en`),
- a concise **Job Summary** (2–3 sentences describing the role itself, sourced from `TailoringPlan.job_summary` with a deterministic fallback to a truncated excerpt of `posting.description`),
- a **Fit Summary** (fit score, direct/transferable match highlights, and rationale),
- major unaddressed gaps (if any; otherwise `"No major gaps flagged"`),
- `missing_posted_at` warning (if set) and any `remaining_warnings` from the 2-pass auditor/compiler,
- a direct `apply_url` link button and explicit `[Approve]` and `[Dismiss]` action buttons.
The publisher SHALL immediately upload the compiled CV and Cover Letter PDFs into that message's thread (`thread_ts`) via `files_upload_v2` and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` on the SQLite `jobs` row.

#### Scenario: Publish drafted job card with job summary and fit summary, and upload PDFs to thread
- **WHEN** a drafted `Pending_Review` job with compiled CV and Cover Letter PDFs is published to Slack
- **THEN** the publisher SHALL post the Block Kit parent card in `#job-drafts` containing both the Job Summary and Fit Summary, upload both PDFs into its `thread_ts`, and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` in SQLite

#### Scenario: Surface missing_posted_at and remaining audit warnings on the review card
- **WHEN** a drafted job has `missing_posted_at=True` or non-empty `remaining_warnings`
- **THEN** the Block Kit parent card MUST render clear warning text for each so the user sees them before approving

### Requirement: Thread-per-job conversational ideation and one-shot re-iteration in Slack
When an authorized user replies inside a tracked `#job-drafts` job thread (`slack_thread_ts` mapped to `job_id` and `langgraph_thread_id`), the handler SHALL invoke `TailoringWorkflowRunner.resume_review(langgraph_thread_id, user_text)` with a `status_callback` wired to post status updates in-thread:
- If the free `scoring_model` intent router classifies the reply as `CHAT`, the handler SHALL post `last_ideation_reply` in-thread and MUST NOT upload new PDFs.
- If classified as `REITERATE`, the `status_callback` SHALL post `"Workshopping now..."` in-thread before drafting runs; once re-compiled, the handler SHALL upload the newly compiled CV and Cover Letter PDFs to the same thread, post any updated reply/warnings, and update `slack_cv_file_id` and `slack_cover_letter_file_id` in SQLite.

#### Scenario: Brainstorming reply posts conversational response without regenerating PDFs
- **WHEN** the user replies in a tracked `#job-drafts` thread with a brainstorming question classified as `CHAT`
- **THEN** the bot SHALL post the ideation reply in-thread and MUST NOT call `files_upload_v2`

#### Scenario: Explicit rewrite reply posts progress feedback and uploads revised PDFs
- **WHEN** the user replies in a tracked `#job-drafts` thread with an explicit rewrite request classified as `REITERATE`
- **THEN** the bot SHALL post `"Workshopping now..."` in-thread, re-run the tailoring graph, upload the revised CV and Cover Letter PDFs into the same thread, and update `slack_cv_file_id` and `slack_cover_letter_file_id` in SQLite

### Requirement: Explicit Block Kit Approve and Dismiss finalization with idempotent card updates
When an authorized user clicks `[Approve]` or `[Dismiss]` on a `#job-drafts` parent card, the handler SHALL resume the job's LangGraph thread with `{"action": "approve"}` or `{"action": "dismiss"}`, update the parent Block Kit message via `chat_update` to remove the `[Approve]` / `[Dismiss]` buttons and display the final status badge (`Ready_to_Submit` or `Rejected`) while preserving the `[Apply ↗]` link, and post a brief confirmation in-thread. Clicking an action button on an already-finalized job MUST be a safe no-op.

#### Scenario: Approve button finalizes job and updates parent card
- **WHEN** the user clicks `[Approve]` on a `Pending_Review` job card
- **THEN** the graph SHALL transition the job to `Ready_to_Submit`, the parent Slack message SHALL be updated to replace action buttons with an approved badge, and the exact `slack_cv_file_id` / `slack_cover_letter_file_id` SHALL remain persisted on the job row

#### Scenario: Dismiss button rejects job and updates parent card
- **WHEN** the user clicks `[Dismiss]` on a `Pending_Review` job card
- **THEN** the graph SHALL transition the job to `Rejected` and the parent Slack message SHALL be updated to replace action buttons with a dismissed badge

#### Scenario: Duplicate click on already-finalized job is a safe no-op
- **WHEN** `[Approve]` or `[Dismiss]` is triggered for a job already in `Ready_to_Submit` or `Rejected`
- **THEN** the handler MUST NOT invoke `resume_review` again and SHALL inform the user ephemerally that the job is already finalized

### Requirement: Deterministic fail-loud manual job drop from Slack via /add-job
The system SHALL expose a `/add-job` slash command accepting a job URL or raw job description text, orchestrated **deterministically in Python** (no agent decides whether to acknowledge, filter, or score):
1. Immediately acknowledge Slack and send an ephemeral `"Adding and evaluating job..."` message.
2. Invoke `submit_manual_job(...)`; if `ManualDropError` is raised, fail loudly with an ephemeral explanation recommending raw JD text without inserting a row into SQLite.
3. If the job is `PreFiltered_Out`, drop it (do not draft) and reply ephemerally with the exact `rejection_reason`.
4. Run Stage 1 fit scoring; if the job is `Scored_Out`, **drop it** (do not draft and do not offer an override button) and reply ephemerally with the fit score, threshold, and exact reason it was scored out.
5. Only if the job enters `Queued_For_Drafting`, invoke the Stage 2 tailoring graph and immediately publish its `#job-drafts` review thread.

#### Scenario: /add-job fails loudly on auth-gated or unparseable URL
- **WHEN** the user runs `/add-job https://blocked.example.com/job` and `submit_manual_job` raises `ManualDropError`
- **THEN** the bot MUST respond ephemerally with the failure reason and recommend supplying raw JD text, and MUST NOT insert a row into SQLite

#### Scenario: /add-job drops and explains when Stage 1 scoring scores the role out
- **WHEN** the user runs `/add-job` with a job that passes pre-filtering but fails Stage 1 fit scoring (`Scored_Out`)
- **THEN** the bot MUST NOT invoke the tailoring graph or post to `#job-drafts`, and SHALL reply ephemerally with the fit score and exact rejection reason

#### Scenario: /add-job with valid passing role drafts and opens a #job-drafts thread
- **WHEN** the user runs `/add-job` with an eligible posting that passes Stage 1 scoring
- **THEN** the bot SHALL draft the role and publish its review card and PDFs to `#job-drafts`
