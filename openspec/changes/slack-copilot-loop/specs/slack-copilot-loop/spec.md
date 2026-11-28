## ADDED Requirements

### Requirement: Dual-transport Slack Bolt application with 3-second ack and per-thread concurrency lock
The system SHALL implement the Slack co-pilot using `slack-bolt` behind an injectable `SlackClient` protocol so all handlers, Block Kit builders, and routing logic are unit-testable offline. The runtime SHALL support two transport modes sharing identical handlers:
- `socket_mode` (default for local development via `SocketModeHandler`), and
- `http` (FastAPI/Starlette HTTP adapter exposing `POST /slack/events`, `POST /slack/interactions`, `POST /slack/commands`, and `GET /healthz` for Cloud Run).
Every interactive event, button action, and slash command MUST acknowledge Slack within 3 seconds and execute LangGraph/Typst work asynchronously on a background worker. Concurrent replies in the same `slack_thread_ts` MUST be serialized or rejected with a polite busy message via a per-thread lock so `SqliteSaver` checkpoints are never raced.

#### Scenario: Ignore bot messages, non-thread channel chatter, and unauthorized users
- **WHEN** a Slack `message` event arrives with `bot_id` set, without a `thread_ts`, in a channel other than `drafts_channel_id`, or from a user not in `allowed_user_ids`
- **THEN** the handler MUST ignore the event without invoking `TailoringWorkflowRunner` or making LLM calls

#### Scenario: Deduplicate retried Slack event_ids
- **WHEN** Slack delivers the same `event_id` twice due to a network retry
- **THEN** the handler MUST process it once and ignore the duplicate delivery

#### Scenario: Prevent concurrent graph execution on rapid replies in the same thread
- **WHEN** a user sends a second reply in a job thread while the first reply is still executing in `TailoringWorkflowRunner`
- **THEN** the handler MUST NOT invoke `resume_review` concurrently and SHALL notify the user in-thread to wait for the current turn to finish

### Requirement: Post drafted jobs to #job-drafts with Block Kit review card and in-thread PDF uploads
When a job reaches `Pending_Review` with `slack_thread_ts is None`, the Slack publisher SHALL post a Block Kit parent card in `drafts_channel_id` containing the company, title, location, work mode, language (`da`/`en`), fit score and summary, major unaddressed gaps (if any), `missing_posted_at` warning (if set), remaining audit/overflow warnings (if any), a direct `apply_url` link button, and explicit `[Approve]` and `[Dismiss]` action buttons. The publisher SHALL immediately upload the compiled CV and Cover Letter PDFs into that message's thread (`thread_ts`) via `files_upload_v2` and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` on the SQLite `jobs` row.

#### Scenario: Publish drafted job card and upload PDFs to thread
- **WHEN** a drafted `Pending_Review` job with compiled CV and Cover Letter PDFs is published to Slack
- **THEN** the publisher SHALL post the Block Kit parent card in `#job-drafts`, upload both PDFs into its `thread_ts`, and persist `slack_thread_ts`, `slack_cv_file_id`, and `slack_cover_letter_file_id` in SQLite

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

### Requirement: Fail-loud manual job drop from Slack via /add-job
The system SHALL expose a `/add-job` slash command accepting a job URL or raw job description text, reusing `submit_manual_job`, Stage 1 fit scoring, and Stage 2 drafting. If URL fetching/parsing fails (`ManualDropError`), the command MUST fail loudly with an ephemeral explanation recommending raw JD text without inserting a row into SQLite. If the submitted job passes scoring into `Queued_For_Drafting`, the handler SHALL immediately draft it and publish its `#job-drafts` review thread.

#### Scenario: /add-job fails loudly on auth-gated or unparseable URL
- **WHEN** the user runs `/add-job https://blocked.example.com/job` and `submit_manual_job` raises `ManualDropError`
- **THEN** the bot MUST respond ephemerally with the failure reason and recommend supplying raw JD text, and MUST NOT insert a row into SQLite

#### Scenario: /add-job with valid passing role drafts and opens a #job-drafts thread
- **WHEN** the user runs `/add-job` with an eligible posting that passes Stage 1 scoring
- **THEN** the bot SHALL draft the role and publish its review card and PDFs to `#job-drafts`
