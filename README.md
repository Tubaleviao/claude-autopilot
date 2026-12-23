# claude-autopilot

Cron job that spends leftover Claude Code budget (5h window + weekly) on roadmap work.

- `autopilot.py` – tick: usage API → pacing policy → pick project → `claude -p` in a git worktree
- `config.example.json` – project priority, thresholds, model. Copy to `config.json` (gitignored) and edit; `projects_dir` accepts `~`
- `prompts/` – implement / review / roadmap prompts (+ common guardrails)
- Local (gitignored): `config.json`, `reports/`, `logs/`, `worktrees/`, `state.json`, `usage-log.jsonl`, `helpers.jsonl`, `PAUSE`

## Policy
- **TAIL** (default): run only in last `tail_minutes` of the 5h window (window start stays free for you), if weekly usage isn't ahead of linear pace.
- **BURN** (`"burn": true` in config.json or `--burn`): spend as fast as possible. Ignores tail, pace line, weekly cap and window-end clamp; runs back-to-back with no `max_runs_per_tick` limit until `max_u5`/`max_u7` is hit, nothing is left to do, or a run fails instantly. Cron restarts it every 10 min, and a burn loop exits before its next run once `autopilot.py` or `config.json` changes, so edits take effect within a tick; a run cut off by the 5h limit is resumed after reset. Leaves no headroom for interactive use.
- **SATURATE**: if filling every remaining window barely reaches 100% weekly (learned `k`), run anytime, even opening a new window.
- **Intra-window pace line**: inside a live window the autopilot may only reach `100 * elapsed_share + u5_pace_margin`% (`u5_pace_margin`, default 15), so it drains leftover budget across the whole window instead of one burst — the rest stays free for you. SATURATE is exempt.
- Per project (priority order): open `autopilot/*` PR → review+fix until no Medium+ (`CLEAN`) → the driver waits for CI and squash-merges (see **CI gate**); else implement the next pending roadmap step **in full** (a step = a whole roadmap section/phase, all its deliverables and acceptance criteria — never a single checklist line, never a "(partial)" PR). While budget remains after a step's PR the run takes the next step (its own branch and PR); a step it cannot finish ends with `INCOMPLETE` and is resumed next run in the same worktree. All exhausted → author 3-6 new feature-sized roadmap steps from deferred steps, open GitHub issues and brainstorming. Review leftovers (`autopilot-followup` issues, one per PR with only Low findings) are never a step on their own: they are folded into a feature step touching the same code, or clustered by area into **sweep** steps that each close 4-12 issues in one PR (at most half the batch, max 3 sweeps per batch).
- **Per-project options** (`project_opts` in config.json, keyed by project): `roadmap` – roadmap path (default `ROADMAP.md`); `push_remote` – contribute from a fork: base branches on `origin/<default>` (upstream), push to this remote, open cross-repo PRs (`--head <owner>:<branch>`), never create issues/labels upstream; `merge: false` – never merge: a clean, green review ends `READY` and the PR is parked by head SHA (new commits re-enable review), and implement treats steps of open PRs as done; `author_roadmap: false` – skip roadmap-authoring mode. `depends_on: "<project>"` (+ optional `context` text for the prompts) – this repo's checks need work in another configured project (e.g. assets repo needing public placeholders in the game repo): runs file one `autopilot-dependency` issue in that project instead of local blocker issues, a review ends `WAITING` and the PR is parked until that issue closes (or the head SHA changes), and the other project's implement runs do open `autopilot-dependency` issues before roadmap steps, even when its roadmap is exhausted. The WAITING review also closes this repo's issues that only asked for that dependency work.
- **Issue reuse**: each review prompt lists the open issues autopilot already filed that mention the PR. The run updates the newest `Follow-ups from PR #N review` issue instead of opening another, reuses existing blocker issues, and merges and closes duplicates left by earlier rounds.
- **Trust boundary**: only PRs authored by the `gh` user from a same-repo branch are reviewed/merged (fork PRs named `autopilot/*` are ignored); for a `push_remote` project, only cross-repo PRs whose head is the `gh` user's fork. Roadmap mode reads only issues by `@me`. Review treats a PR shipping part of a roadmap step as Medium+ and completes the step before merging.
- **Blocked (needs a human)**: when an implement/roadmap run ends `BLOCKED` — a real blocker such as an architecture decision, missing credentials, hardware or a manual acceptance criterion — the project is **parked** in `state.json` (`human_blocked`), its pending resume is dropped, and the tick moves on to the next project instead of retrying the same step forever. The park is released automatically when `ROADMAP.md` changes (different hash: a human edited the plan), or by hand with `--unblock <project>`. `--force` ignores the park. One alert per block, not one per tick.
- **Step floor**: no new implement/roadmap run starts with less than `min_step_minutes` (30) of budget — a whole step would not fit. Reviews and resumes still run. Branches are named by the driver: `autopilot/<MMDD>-<session6>-<slug>`.
- **Telegram**: stuck/BLOCKED/self-review notify at once; routine events (PR opened/merged, resumes) are batched into one digest every `digest_minutes` (60; 0 = send each immediately).
- **Starved roadmaps**: roadmap authoring normally runs only when no project has implement work. A project whose last precheck/run found no pending step (roadmap unchanged since) and that had no roadmap run for `starved_roadmap_days` (3) gets one ahead of the other projects' implement work.
- **Streak rule**: if the last `streak_limit` (5) opened PRs were all in one project, that project is skipped for new work until another project has opened a PR (open PRs are still reviewed; falls back to it if nothing else has work). Open PRs across all projects are reviewed before new implement work.
- **Open-PR limit**: `max_open_prs` (3) per project. At the limit nothing new starts, except the fix for a red default branch, and an interrupted implement run is put on hold (`held` in `state.json`, unfinished work committed on its local branch) until there is room. The driver enforces this between runs; within one run the prompt states how many PRs may still be opened. Parked PRs do not count.
- **Order**: open PRs are reviewed oldest first; a PR stacked on another open PR waits for its base, then is moved to the default branch.

## Usage
    python3 autopilot.py --dry-run
    python3 autopilot.py --simulate "u5=60 r5=20 u7=10 r7=96" --dry-run
    python3 autopilot.py --burn --dry-run   # burn mode decision
    python3 autopilot.py --force --project my-project --mode implement
    python3 autopilot.py --unblock project-nihon   # release a BLOCKED park
    touch PAUSE   # disable;  rm PAUSE to resume

Needs `gh` authenticated. Cron line:

    */10 * * * * PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin HOME=$HOME flock -n /path/to/claude-autopilot/lock python3 /path/to/claude-autopilot/autopilot.py >> /path/to/claude-autopilot/logs/tick.log 2>&1

## Pacing (ramp)
`fill = (100-u7) / windows_left / (k*100)` = share of each remaining 5h window that must be burned to still hit 100% weekly.
Allowed tail = `max(tail_minutes, fill*ramp_gain*300)`; `>=300` → SATURATE (any time, opens windows). A week left untouched ramps up from day 1 instead of waiting for the last hours. Within a tick the job runs back-to-back (up to `max_runs_per_tick`), re-reading usage after each run.

The tail only says *when* the autopilot may start; the intra-window pace line says *how much* it may hold. It stops spending once `u5` reaches `100 * elapsed_share + u5_pace_margin`, so a burst can no longer drain the window hours before it expires.

## Resume
Every run gets a known `--session-id`. If a run ends without its status marker (killed at time limit, usage limit hit, crash) — or with `INCOMPLETE` (the step is unfinished) — the session is stored in `state.json` (`pending`) and the next run resumes it (`claude --resume`) in the same worktree without resetting it, before picking new work. Dropped after `max_resumes` (3), `resume_max_hours` (48) or if its PR is gone. Markers are matched loosely (`STATUS: X`, `**X**`, `X (note)` all count), so a decorated marker is no longer mistaken for a missing one.

## Weekly cap (anti front-loading)
Autopilot never pushes weekly usage past `pace + pace_margin` (pace = linear share of the week elapsed, margin 4 pts), re-checked after every run. The tail only decides *when* it may start; this cap decides *how much* it may spend. With no window open it starts one only if clearly behind the line (`fill >= open_window_fill` and `u7 < pace`).

## CI gate (driver-side merge)
A review run never waits for CI or merges. A clean review ends `CLEAN`; the driver records the PR head in `state.json` (`ci_wait`) and, on every tick (even when pacing says skip, since merging spends no budget), reads the PR's check rollup with `gh` — no model tokens:
- **green** → `gh pr merge --squash --delete-branch --match-head-commit <sha>` (a `merge: false` project is parked `READY` instead). No checks reported counts as green when the repo has no workflows, or after `ci_settle_minutes` (5) when none triggered; fork CI awaiting maintainer approval counts as green for `merge: false`.
- **red only on jobs the default branch also fails** (latest completed push run per workflow) → the PR keeps waiting (one `WAITING` gate row, no review run). Once the default branch is green, it goes back to review with a note to merge the default branch in first.
- **red** → the failed job logs (annotations + lines before the first `##[error]`) are condensed by Haiku and stored (`ci_context`); the PR goes back to review, whose prompt shows the summary under CI STATUS as a Medium+ finding.
- **conflict with the default branch** → with `project_opts.<project>.auto_resolve` set, `conflicts.py` merges the default branch in (separate worktree `<project>-merge`), settles the roadmap's done line and priority table and the `generated` paths by rule, runs `commands`, and pushes; CI then judges the new head, with no review run (`CONFLICT_SETTLED`). Any other conflict goes back to review. The same step runs before each review.
- **still pending after `ci_timeout_minutes` (30)** or **merge failed** (conflict) → back to review with that note.
- **Default branch red for `main_red_fix_hours` (2)** (tracked as `main_red` in `state.json`) → the next implement prompt for that project says to fix it first in a PR titled `Fix <default> CI: ...`, with Haiku's summary of the failing jobs. This overrides `impl_exhausted` and the precheck, and stops once such a PR is open.
- New commits on the PR drop the wait. A PR waiting on CI is not reviewed. Gate outcomes go to `runs.jsonl` as `mode: "gate"` rows (`MERGED`, `READY`, `CI_FAILED`, `CI_TIMEOUT`, `MERGE_FAILED`).

## Models
`model_by_mode` in `config.json`: roadmap authoring and the weekly self-review run on `opus` (alias → latest Opus); everything else uses `model` (sonnet).

`helper_model` (default `haiku`) runs tool-less one-shot helpers; each falls back to plain Python if the call fails. Calls are logged to `helpers.jsonl` (cost per task in `analyze.py`):
- **cisummary**: condenses failed CI logs for the next review (`prompts/cisummary.md`).
- **digest**: rewrites a Telegram digest of `digest_summary_min_events` (6)+ events into one line per project (`prompts/digest.md`).
- **precheck**: before a new Sonnet implement run, reads the roadmap and answers `PENDING: <step>` or `NONE` (`prompts/precheck.md`). `NONE` marks the project `impl_exhausted` without the Sonnet run. Biased to `PENDING` when unsure; skipped for `merge: false` projects and when dependency issues are open. `"precheck": false` disables it.

## Telemetry + weekly self-review
- `runs.jsonl`: one row per run (mode, model, duration vs budget, cost, turns, marker, interruption, usage before/after). `usage-log.jsonl`: one row per tick incl. the decision and its reason.
- `python3 analyze.py [--days 7]` prints the summary (run efficiency, PR iterations per merge, window utilization/wasted headroom, week trajectory, skip reasons, learned k).
- Once per weekly limit period (first GO tick after the weekly usage reset, i.e. Monday night; falls back to every `selfreview_days` if the reset time is unknown), once ≥ `selfreview_min_runs` runs exist, the next GO tick runs an Opus self-review (`prompts/selfreview.md`) before other work. Force: `python3 autopilot.py --force --mode selfreview`.
- Guardrails (enforced by the driver after the run): it may change at most 3 whitelisted numeric config keys inside `BOUNDS` (see autopilot.py); edits to autopilot.py / analyze.py / prompts / any other config key are reverted. Prompt/code ideas go to `reports/<date>-selfreview.md` as proposals for you to approve. Backups: `reports/backup-*`.

## Pruning
After a *completed* weekly self-review (`REVIEW_DONE`) the job prunes: per-run `logs/*.log|.err` older than `log_keep_days` (14), `tick.log` lines older than that (trimmed in place, safe with cron's append handle), `usage-log.jsonl` / `runs.jsonl` / `helpers.jsonl` rows and `reports/backup-*` / `stats-*` older than `data_keep_days` (90). Retention keys are not editable by the self-review. Manual: `python3 autopilot.py --prune [--dry-run]`.
