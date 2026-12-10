# Session Handoff: `sabetsain/job-agent`

**Last Updated:** 2026-12-09
**Branch / Commit:** `main` @ `a9fbafc` (PR #2 merged)

## Current State

- **Core Specs & Implementation:**
  - `schemas-and-ingestion` — synced & archived under `openspec/changes/archive/2026-11-22-schemas-and-ingestion/`.
  - `opencode-and-tailoring-graph` — synced & archived under `openspec/changes/archive/2026-11-28-opencode-and-tailoring-graph/`.
  - `slack-copilot-loop` — implemented & unit-tested (`openspec/changes/slack-copilot-loop/`), not yet live-verified in Slack or archived.
- **Live OpenCode Go End-to-End Verification (PR #2):**
  - Ran a real end-to-end test against OpenCode Go (`deepseek-v4.1-flash` + `deepseek-v4-pro`) on the **Heyra — Associate Forward Deployed Engineer** posting.
  - Fixed OpenCode Go HTTP 400 rejection in `src/job_agent/llm/client.py` by sending `User-Agent: job-agent/0.1.0` and a stable `x-opencode-session` header (covered in `tests/test_llm_and_prompts.py`).
  - Compiled 1-page Typst PDFs committed under `docs/heyra-associate-fde-cv.pdf` and `docs/heyra-associate-fde-cover-letter.pdf` (0 deterministic audit violations, 0 page-overflow warnings).
- **Typst Template & Readability Redesign:**
  - Redesigned `src/job_agent/rendering/templates/cv.typ` and `cover_letter.typ` to a Clean Nordic sans-serif aesthetic using vendored offline **Inter 4.0** fonts (`src/job_agent/rendering/templates/fonts/`, passed via `font_paths` in `src/job_agent/rendering/compiler.py`) while preserving the `#26428b` deep navy accent, single-column ATS layout, and `[10.0, 12.0]` default `LayoutGuardrails`.
  - Fixed Typst `stack` spacing and explicit `#h(0.6em)` dot separators for a generous 2-row letterhead, added clean clickable URL display (stripping `https://www.` while preserving PDF link annotations), automatic `YYYY-MM` date humanization (`en`/`da`), soft `#cbd5e1` section dividers, bold-lead education highlights, aligned 2-column Skills grid, cohesive multi-page CV flow with localized footer (`Page X of Y` / `Side X af Y`, hidden on 1-page CVs), and wide editorial margins (`2.4cm` CV sides, `2.55cm` Cover Letter sides with `1.04em` leading).
  - Recompiled `docs/heyra-associate-fde-cv.pdf` (~1.72 pages, clean break before `Projects`, full un-compressed content) and `docs/heyra-associate-fde-cover-letter.pdf` (1 page, ~84% fill) at `10.0pt` Inter with 0 mechanical audit violations.
  - Codified the CV (`1 page` or `1.5–2 pages`, never `< 1.5` pages) and Cover Letter (`1 page`) page-budget and negative-space rule into `docs/INTENT.md` (`Design Integrity`).
  - Offline test suite verified: `.venv/bin/pytest -q` → **255 passed, 0 failed** (including 2 new tests in `tests/test_rendering.py` for ISO date humanization and clean clickable URL annotations).
- **Local Configs (gitignored, not committed):**
  - Real `config/master_profile.yaml`, `config/target_roles.yaml`, `config/llm.yaml`, and `config/sources.yaml` were populated in the dev environment (with `timeout_seconds: 180.0` and `reasoning_effort: "low"` in `config/llm.yaml`).

## Open Findings from Live Run (Actionable Follow-Ups)

1. **Stretch-tier `fit_score` gate calibration (`src/job_agent/scoring/scorer.py`):**
   - Heyra hit `100%` must-have coverage (`0` missing must-haves, `0` major gaps) and `8.735/10` overall `fit_score`, but was `Scored_Out` because `scorer.py` gates *both* `must_have_coverage >= 0.95` and overall weighted `fit_score >= 9.50/10` (allowing missing nice-to-haves to veto a 100% must-have match).
   - Surface and resolve against `docs/INTENT.md` before changing the spec/scorer.
2. **Cover letter date injection (`src/job_agent/prompts/writer.md` / `src/job_agent/graph/nodes.py`):**
   - Writer hallucinated `May 7, 2026` because today's date is not injected deterministically into the Writer/Compiler context.
3. **Auditor truthfulness tightening (`src/job_agent/prompts/auditor.md`):**
   - Generated CV profile and Cover Letter paragraph 1 echoed the JD's `"senior stakeholders"` wording rather than the candidate's verified `"external design partners"`. Tighten the LLM auditor to catch JD-echoed stakeholder claims not anchored in `master_profile.yaml`.
4. **OpenCode Go defaults (`config/llm.example.yaml`):**
   - Default `timeout_seconds: 60.0` timed out on `deepseek-v4-pro` Writer calls; unset `reasoning_effort` caused `llm_auditor` to exceed 5 minutes. Consider updating defaults in `config/llm.example.yaml` (`timeout_seconds: 180.0`, `reasoning_effort: "low"`).
5. **Workable JS-rendered URLs (`src/job_agent/sources/manual.py`):**
   - `apply.workable.com` stalled on raw `httpx` fetch in the remote VM; ingested cleanly via `job-agent add --file`.
6. **CV page-budget guardrail alignment (`src/job_agent/schemas/preferences.py` / `src/job_agent/rendering/compiler.py`):**
   - `docs/INTENT.md` now allows CVs to be either `1 page` or `1.5–2 pages` (never an awkward partial overflow under `1.5` pages), while `LayoutGuardrails.max_cv_pages` still defaults to `1` with no minimum page-2 fill check yet. Align spec/guardrails when ready.

## Immediate Next Steps

1. **Resolve & patch the live-run findings above** (date injection, stretch-tier gate decision vs. `docs/INTENT.md`, auditor truthfulness tightening, `llm.example.yaml` timeout/effort defaults).
2. **Live Slack smoke test:** Configure `config/slack.yaml` and Slack tokens in `.env`, verify `job-agent slack serve` + `job-agent run --notify-slack` (thread `CHAT`, `REITERATE`, `[Approve]`/`[Dismiss]`, `/add-job`).
3. **Archive `slack-copilot-loop`:** Once live-verified, sync `openspec/changes/slack-copilot-loop/specs/` into `openspec/specs/` and archive under `openspec/changes/archive/`.
4. **Next roadmap items** (see `docs/INTENT.md` & `openspec/config.yaml`):
   - `weekly-profile-checkin` (`#profile-updates` Sunday prompt consuming `profile_update_suggestions`).
   - Gmail inbox monitoring + Google Calendar interview sync + Google Sheets tracker view.
   - GCP Cloud Run (`--mode http` + `--no-cpu-throttling`), Cloud Scheduler, and Cloud SQL Postgres migration.

## Key References

- Project intent: `docs/INTENT.md`
- OpenSpec config: `openspec/config.yaml`
- Active change: `openspec/changes/slack-copilot-loop/design.md` & `tasks.md`
- Live test PDFs: `docs/heyra-associate-fde-cv.pdf`, `docs/heyra-associate-fde-cover-letter.pdf`

## Suggested Skills

- `openspec-sync-specs` / `openspec-archive-change` — sync & archive `slack-copilot-loop` after live Slack verification.
- `openspec-new-change` / `openspec-ff-change` — spec the next roadmap change (`weekly-profile-checkin` or scorer/writer calibration).
- `github` — branch, PR, and merge workflows via `gh`.
- `tdd` — test-first development when patching scorer, date injection, and auditor rules.
