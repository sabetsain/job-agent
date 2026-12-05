## MODIFIED Requirements

### Requirement: SQLite job and application state persistence
The system SHALL persist ingested jobs and application lifecycle metadata in a local SQLite database (`data/job_agent.db`) via a `JobRepository` abstraction using standard SQL compatible with future migration to Cloud SQL Postgres. Because Slack PDF delivery serves as final document storage (no Google Drive required), each record SHALL store `job_id` (primary key), `source`, `external_id`, `title`, `company`, `location`, `work_mode`, `language`, `apply_url`, `description`, `status` (`Pending_Scoring`, `PreFiltered_Out`, `Scored_Out`, `Queued_For_Drafting`, `Expired`, `Pending_Review`, `Revising`, `Ready_to_Submit`, `Applied`, `Interviewing`, `Rejected`), `rejection_reason`, `fit_score`, `fit_breakdown_json`, `cv_pdf_path`, `cover_letter_pdf_path`, `slack_thread_ts`, `slack_cv_file_id`, `slack_cover_letter_file_id`, `gmail_thread_id`, `langgraph_thread_id`, `posted_at`, `application_deadline`, `created_at`, and `updated_at`. Initializing `JobRepository` on an existing SQLite database lacking `slack_cv_file_id` or `slack_cover_letter_file_id` SHALL non-destructively add the missing columns via `ALTER TABLE`.

#### Scenario: Non-destructively upgrade existing SQLite database with Slack file ID columns
- **WHEN** `JobRepository` initializes against an existing SQLite database created before `slack-copilot-loop`
- **THEN** it SHALL add `slack_cv_file_id` and `slack_cover_letter_file_id` columns without losing existing job rows

#### Scenario: Look up a job by its Slack thread timestamp
- **WHEN** a Slack reply arrives with `thread_ts` matching a persisted job's `slack_thread_ts`
- **THEN** `JobRepository.get_job_by_slack_thread_ts(thread_ts)` SHALL return the corresponding `StoredJob` (or `None` if untracked)

#### Scenario: Query unposted Pending_Review jobs for clean crash recovery
- **WHEN** SQLite contains a `Pending_Review` job with `slack_thread_ts=None` from an interrupted publish run
- **THEN** `JobRepository.list_unposted_review_jobs()` SHALL return that row so the next Slack publish pass posts it cleanly

### Requirement: CLI ingestion, manual drop, and state inspection commands
The system SHALL provide CLI commands (`job-agent ingest`, `job-agent add`, `job-agent list`, `job-agent score`, `job-agent draft [--notify-slack]`, `job-agent run [--notify-slack]`, `job-agent queue`, `job-agent review <job_id>`, and `job-agent slack serve [--mode socket_mode|http]`) to execute once-daily discovery + pre-filtering + retention cleanup, manually submit a job posting with loud failure reporting, score all `Pending_Scoring` jobs into the draft queue, drain up to `daily_draft_limit` queued jobs through the tailoring graph (optionally publishing them and any unposted `Pending_Review` jobs to `#job-drafts` in Slack), execute the full daily pipeline manually (`job-agent run --notify-slack`, reused directly by future cron / Cloud Scheduler jobs), inspect queue depth and stored jobs, interactively review jobs from the terminal, and run the Slack co-pilot bot.

#### Scenario: Run full manual daily cycle with Slack publishing (reused by cron)
- **WHEN** the user (or a scheduled cron / Cloud Scheduler job) executes `job-agent run --notify-slack`
- **THEN** the CLI SHALL run `ingest`, `score`, and `draft --notify-slack` in sequence, publishing newly drafted jobs as well as any previously unposted `Pending_Review` jobs (`slack_thread_ts IS NULL`) to `#job-drafts`

#### Scenario: Draft and publish queued jobs to Slack via CLI
- **WHEN** the user executes `job-agent draft --notify-slack`
- **THEN** the CLI SHALL drain up to `daily_draft_limit` queued jobs through the tailoring graph and publish each resulting `Pending_Review` job (as well as any unposted `Pending_Review` job with `slack_thread_ts IS NULL`) to `#job-drafts` with compiled PDFs uploaded in-thread

#### Scenario: Start Slack bot via CLI in Socket Mode or HTTP mode
- **WHEN** the user executes `job-agent slack serve` (or `job-agent slack serve --mode http`)
- **THEN** the CLI SHALL load `config/slack.yaml`, verify required Slack secret env vars are present, and start the configured transport runtime
