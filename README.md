# claude-autopilot

Cron job (Linux, macOS) or scheduled task (Windows) that spends leftover Claude Code budget on roadmap work: each tick reads usage, decides whether to run, picks a project and runs `claude -p` in a git worktree.

- `autopilot.py` – the tick · `analyze.py` – stats · `schedule_chart.py` – redraws the chart below · `prompts/` – run prompts · `compat.py` – OS differences · `windows_task.py` – Windows scheduling
- `config.example.json` → copy to `config.json` (gitignored) and edit. Also local: `reports/`, `logs/`, `worktrees/`, `state.json`, `*.jsonl`, `PAUSE`

## Setup
Needs Python 3.9+, `gh` logged in, and Claude Code logged in with a Pro/Max subscription.

1. `cp config.example.json config.json`, then set `projects` to your project **folder names** under `projects_dir` and fix or delete the `project_opts` example. Every key is explained in [docs/config.md](docs/config.md). Each project needs a GitHub `origin` and a `ROADMAP.md`.
2. `mkdir -p logs && python3 autopilot.py --dry-run` should print a decision.
3. On Linux and macOS, add to `crontab -e` (PATH must reach `claude` and `gh`):

       */10 * * * * PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin HOME=$HOME flock -n /path/to/claude-autopilot/lock python3 /path/to/claude-autopilot/autopilot.py >> /path/to/claude-autopilot/logs/tick.log 2>&1

For a second lane add the same line with `lock2` and `--lane 2`, and set `"lanes": 2`.

### Windows
Runs natively, without WSL. Also needs [Git for Windows](https://git-scm.com/download/win); `gh` installs with `winget install GitHub.cli`, then `gh auth login`. In PowerShell, from this folder:

    copy config.example.json config.json    # then edit it
    python autopilot.py --dry-run           # should print a decision
    python windows_task.py install          # instead of cron: a task every 10 minutes, no admin rights needed

`python windows_task.py uninstall` removes it. For a second lane also run `install --lane 2` and set `"lanes": 2`. The task runs hidden, only while you are logged on, and writes to `logs/tick.log`. Pause with `New-Item PAUSE`.

### Controls
`touch PAUSE` disables it; `--force --project X --mode implement` runs now; `--unblock X` releases a BLOCKED park.

## Claude usage limits
Two limits apply at once:
- **5h window** (`u5`): starts with the first message sent while no window is open and lasts 5 hours, then resets to 0. Windows are not fixed slots: nothing runs until someone (you or autopilot) sends a message.
- **Weekly** (`u7`): one budget per 7 days, reset at a fixed time. Each 5h window spends only part of it (`k` = weekly % per 1% of a window, learned from `usage-log.jsonl`).

## When it runs
![Autopilot schedule over one week with no manual usage](docs/weekly-schedule.svg)

Simulated week with no manual usage (one setup, k = 0.10, work always available; redraw for yours with `python3 schedule_chart.py`). Autopilot opens a window only when the weekly total falls behind the linear pace line, so after a reset it waits a few hours, then opens one about every 15 h and works ~4 h a day. When you use Claude, your messages open the windows and autopilot only takes their tail.

- **TAIL** (default): start only in the last minutes of a window. Tail = `max(tail_minutes, fill*ramp_gain*300)`, where `fill = (100-u7) / windows_left / (k*100)` is the share of each remaining window needed to reach 100% weekly, so a week left unused ramps up early.
- **SATURATE** (tail ≥ 5h): weekly is far behind; run any time and open windows.
- **Open a window** only if `fill >= open_window_fill` and `u7` is below pace.
- **Weekly cap**: never above linear pace + `pace_margin`. **Intra-window pace line**: `u5` stays ≤ `100*elapsed_share + u5_pace_margin`, so the rest of the window stays free for you (SATURATE exempt).
- **BURN** (`"burn": true` or `--burn`): spend as fast as possible until `max_u5`/`max_u7`; no headroom left for you.
- Runs go back-to-back within a tick (`max_runs_per_tick`), re-reading usage after each. No new step starts with less than `min_step_minutes` (30) left.
- **Lanes** (`lanes`, default 1): with spare budget (BURN/SATURATE) several runs go at once, one per project. Each lane is its own cron line (`autopilot.py --lane 2`, own flock file). Lanes share state, CI gating, merges and the digest under one lock (`locks/book.lock`) released only while `claude -p` runs; a project lock (`locks/<project>.lock`) keeps a project to one run, and other lanes skip it. Both lanes may start a run just below `max_u5`, so a window can overshoot by one run (cut-off runs resume).

## What it works on
Projects take turns: the one whose last run is oldest goes first, and one with nothing to do passes. On its turn a project gets one run:
1. Open `autopilot/*` PR → review + fix until clean (`CLEAN`), then the driver merges it (CI gate).
2. Else implement the next roadmap step **in full** (a whole section/phase, never a partial PR), one branch + PR per step (`autopilot/<MMDD>-<session6>-<slug>`). Unfinished → `INCOMPLETE`, resumed next run.
3. Roadmap exhausted → author 3-6 new steps from deferred items, issues and ideas. Low review findings become `autopilot-followup` issues, folded into later steps or into sweep steps (4-12 issues each).

Rules:
- **Trust**: only PRs by the `gh` user from same-repo branches (or the user's fork for `push_remote`) are reviewed/merged; roadmap mode reads only `@me` issues.
- **Blocked**: a `BLOCKED` run parks the project until its roadmap file changes or `--unblock`.
- **Streak**: after `streak_limit` (5) PRs in one project, it is skipped for new work until another project opens a PR.
- **Open-PR limit**: at `max_open_prs` (3) in a project nothing new starts there, except the fix for a red default branch; an interrupted implement run is held until there is room. Enforced between runs; within a run the prompt states how many PRs may still be opened. Parked PRs do not count.
- **Order**: PRs are reviewed oldest first. One stacked on another open PR waits for its base, then is moved to the default branch.
- **Step claims** (no duplicate work with manual sessions): every Claude session on the machine shares claims in `~/.claude/claims/` via `~/.claude/bin/claim` (enforced by a global hook). Steps claimed by other sessions count as done in the pre-check and the implement prompt. The driver claims the pre-check's step as `autopilot:<project>` before launching, keeps it while a run will resume (`claim_resume_hours`, 168) and releases it when the run ends. Without the claim module, this is skipped.
- **Starved roadmaps**: a project with no pending step and no roadmap run for `starved_roadmap_days` (3) gets one ahead of others.
- **Per-project options** (`project_opts`): `roadmap` path, or `board` (phase order on a GitHub project, one spec file per phase); `push_remote` (work from a fork, cross-repo PRs, no upstream issues); `merge: false` (stop at `READY`); `author_roadmap: false`; `depends_on` + `context` (this repo's work needs another project first: files `autopilot-dependency` issues there and waits on them).

## CI gate
Reviews never wait for CI. On `CLEAN`, the driver checks the PR every tick with `gh` (no tokens):
- green (or no checks after `ci_settle_minutes`) → squash-merge (`merge: false` → `READY`)
- red → Haiku summarises the failed logs and the PR goes back to review; red only on jobs also failing on the default branch → wait
- merge conflict → with `project_opts.<project>.auto_resolve`, `conflicts.py` settles keyed CSV catalogs and generated files by rule and pushes, and CI judges the new head without a review run; any other conflict goes back to review
- pending after `ci_timeout_minutes` (30) → back to review
- jobs GitHub never started over billing → ignored until `ci_billing_bypass_until` (off by default), otherwise re-run hourly while the PR waits
- default branch red for `main_red_fix_hours` (2) → next implement run fixes it first

## Resume
Each run has a known session id. A run cut off (time/usage limit, crash) or ending `INCOMPLETE` is resumed with `claude --resume` in the same worktree, up to `max_resumes` times within `resume_max_hours`.

## Models
`model` (sonnet) for runs; `model_by_mode` puts roadmap authoring and self-review on opus. `helper_model` (haiku) does one-shot helpers with Python fallbacks: CI log summaries, Telegram digests, and a precheck that skips implement runs when no roadmap step is pending (`"precheck": false` to disable).

## Telemetry, self-review, pruning
- `runs.jsonl` (one row per run), `usage-log.jsonl` (one row per tick with the decision). `python3 analyze.py [--days 7]` summarises them.
- Once per weekly limit period (first GO tick after the weekly reset; every `selfreview_days` (7) if the reset time is unknown) an Opus self-review runs. It may change at most 3 numeric config keys within `BOUNDS`; other edits are reverted and ideas go to `reports/<date>-selfreview.md`.
- After a self-review, logs older than `log_keep_days` (14) and data older than `data_keep_days` (90) are pruned (`--prune [--dry-run]` by hand).
- Telegram: urgent events at once, routine ones batched every `digest_minutes` (60).
