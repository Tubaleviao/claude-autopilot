"""python3 -m unittest test_autopilot   (no network, no model runs)"""
import json, subprocess, sys, tempfile, time, types, unittest
from pathlib import Path
from unittest import mock

import autopilot as ap
import compat
import conflicts


H = "keys,en,pt_BR\n"


class MergeKeyed(unittest.TestCase):
    def test_both_sides_add_and_edit(self):
        base = H + "a,A,A\nb,B,B\nc,C,C\n"
        branch = H + "a,A,A\nb,B,B\nb2,\"two\nlines\",X\nc,C,C\n"   # adds b2 (multi-line field)
        main = H + "a,A1,A1\nb,B,B\nc,C,C\nd,D,D\n"                  # edits a, adds d
        self.assertEqual(conflicts.merge_keyed(base, branch, main),
                         H + "a,A1,A1\nb,B,B\nb2,\"two\nlines\",X\nc,C,C\nd,D,D\n")

    def test_delete_and_new_file(self):
        self.assertEqual(conflicts.merge_keyed(H + "a,A,A\nb,B,B\n", H + "a,A,A\n", H + "a,A,A\nb,B,B\nc,C,C\n"),
                         H + "a,A,A\nc,C,C\n")
        self.assertEqual(conflicts.merge_keyed("", H + "x,X,X\n", H + "y,Y,Y\n"), H + "y,Y,Y\nx,X,X\n")

    def test_refusals(self):
        base = H + "a,A,A\n"
        for branch, main, why in ((H + "a,1,1\n", H + "a,2,2\n", "both sides"),
                                  ("keys,en\na,A\n", base, "header"),
                                  (H + "a,A,A\na,B,B\n", base, "duplicate")):
            with self.assertRaisesRegex(conflicts.Refused, why):
                conflicts.merge_keyed(base, branch, main)


class Resolve(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.t = Path(td.name)
        self.repo = self.t / "repo"
        self.g("init", "-q", "--bare", "-b", "main", str(self.t / "o.git"), cwd=self.t)
        self.g("clone", "-q", str(self.t / "o.git"), str(self.repo), cwd=self.t)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            self.g("config", k, v)
        self.g("checkout", "-q", "-b", "main")
        self.commit("main", {"gen": "0\n", "code": "0\n"})

    def g(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, branch, files):
        for f, t in files.items():
            (self.repo / f).write_text(t)
        self.g("add", "-A")
        self.g("commit", "-q", "-m", "c")
        self.g("push", "-q", "origin", branch)
        return self.g("rev-parse", "HEAD")

    def fork(self, branch_files, main_files):
        self.g("checkout", "-q", "-b", "pr")
        sha = self.commit("pr", branch_files)
        self.g("checkout", "-q", "main")
        self.commit("main", main_files)
        return sha

    def go(self, sha):
        return conflicts.resolve(self.repo, self.t / "wt", "main", "pr", sha,
                                 {"generated": ["gen"], "commands": [[sys.executable, "-c", "open('gen', 'w').write('regenerated\\n')"]]})

    def test_settles_and_pushes(self):
        sha = self.fork({"gen": "pr\n"}, {"gen": "main\n"})
        self.assertTrue(conflicts.conflicts(self.repo, "main", "pr"))
        new = self.go(sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/pr").split()[0], new)
        self.assertEqual(self.g("show", f"{new}:gen"), "regenerated")
        self.assertFalse(conflicts.conflicts(self.repo, "main", "pr"))

    def test_code_conflict_refused_and_not_pushed(self):
        sha = self.fork({"code": "pr\n"}, {"code": "main\n"})
        for _ in range(2):  # the refused merge must not break the next attempt
            with self.assertRaisesRegex(conflicts.Refused, "conflicts in code"):
                self.go(sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/pr").split()[0], sha)

    def test_keyed_settled(self):
        sha = self.fork({"ui.csv": H + "a,A,A\nb,B,B\n"}, {"ui.csv": H + "a,A,A\nc,C,C\n"})
        new = conflicts.resolve(self.repo, self.t / "wt", "main", "pr", sha, {"keyed": ["ui.csv"]})
        self.assertEqual(self.g("show", f"{new}:ui.csv") + "\n", H + "a,A,A\nb,B,B\nc,C,C\n")

    def test_moved_head_refused(self):
        self.fork({"gen": "pr\n"}, {"gen": "main\n"})
        with self.assertRaisesRegex(conflicts.Refused, "moved"):
            self.go(self.g("rev-parse", "origin/main"))


def pr(n, base="main", **k):
    return dict(number=n, title=f"p{n}", headRefName=f"autopilot/b{n}", headRefOid=f"s{n}", baseRefName=base,
                labels=[], isCrossRepository=False, headRepositoryOwner={"login": "me"}, author={"login": "me"}, **k)


class DriverBase(unittest.TestCase):
    """GitHub, state.json and the model are faked; the driver's decisions are real."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.state, self.prs, self.merged = {"p": {}}, [], []
        import copy, json
        fakes = dict(AP=Path(td.name), RUNS_F=Path(td.name) / "runs", STATE_F=Path(td.name) / "state.json",
                     CFG=dict(projects=["p"], pr_scope="autopilot", max_open_prs=3, max_review_iterations=8,
                              resume_max_hours=48, max_resumes=4, project_opts={}),
                     repo_info=lambda p: (Path(td.name), "o/p", "main"), gh_login=lambda: "me",
                     sh=self.sh, notify=lambda *a, **k: None, log=lambda *a: None, main_ci=lambda p: [],
                     exhausted=lambda *a: False)
        for k, v in fakes.items():
            m = mock.patch.object(ap, k, v)
            m.start()
            self.addCleanup(m.stop)
        ap.save_state(self.state)
        self.args = types.SimpleNamespace(project=None, mode=None, force=False)

    def sh(self, cmd, cwd=None, check=True):
        if cmd[:3] == ["gh", "pr", "list"] and "open" in cmd:
            import json
            return json.dumps(list(reversed(self.prs)))  # gh lists newest first
        return ""

    def choose(self):
        return ap._choose_work(self.state, self.args, ["p"], ["p"])

    def save(self, **st):
        self.state["p"].update(st)
        ap.save_state(self.state)


class Driver(DriverBase):
    def test_oldest_first(self):
        self.prs = [pr(1), pr(2), pr(3)]
        self.assertEqual(self.choose()[2]["pr"], 1)

    def test_base_before_its_stack(self):
        self.prs = [pr(1, base="autopilot/b2"), pr(2)]
        self.assertEqual(self.choose()[2]["pr"], 2)

    def waiting(self, *nums):
        self.save(ci_wait={str(n): dict(sha=f"s{n}", since=time.time()) for n in nums})

    def test_cap_stops_new_work(self):
        self.prs = [pr(1), pr(2), pr(3)]
        self.waiting(1, 2, 3)
        self.assertIsNone(self.choose())
        self.prs.pop()
        self.assertEqual(self.choose()[1], "implement")

    def test_cap_lets_the_main_fix_through(self):
        self.prs = [pr(1), pr(2), pr(3)]
        self.waiting(1, 2, 3)
        self.save(main_red=dict(since=0, names=["x"]))
        self.assertEqual(self.choose()[1], "implement")
        self.assertIn("red CI", ap.room_rule("p"))

    def test_parked_prs_do_not_count(self):
        self.prs = [pr(1), pr(2), pr(3)]
        self.save(parked_prs={"1": "s1"})
        self.assertEqual(ap.pr_room("p"), 1)

    def test_pending_run_is_held_and_released(self):
        self.prs = [pr(1), pr(2), pr(3)]
        self.save(pending=dict(mode="implement", session_id="abc", extra={}, reason="r", ts=100.0, resumes=1))
        ap.hold_or_release(self.state, ["p"])
        self.assertNotIn("pending", self.state["p"])
        self.assertIsNone(ap.find_pending(self.state, ["p"]))
        self.prs.pop()
        ap.hold_or_release(self.state, ["p"])
        self.assertEqual(self.state["p"]["pending"]["session_id"], "abc")
        self.assertNotIn("held", self.state["p"])

    def gate(self, resolve=lambda p, n, b, s: (s, None)):
        with mock.patch.object(ap, "ci_status", lambda *a: ("pass", [])), \
             mock.patch.object(ap, "auto_resolve", resolve), \
             mock.patch.object(ap, "merge_pr", lambda p, k, s, prs: self.merged.append((k, s))):
            ap.process_ci_waits(["p"])
        return ap.load_state()["p"]

    def test_gate_merges_green_but_not_stacked(self):
        self.prs = [pr(1), pr(2, base="autopilot/b1")]
        self.waiting(1, 2)
        st = self.gate()
        self.assertEqual(self.merged, [("1", "s1")])
        self.assertIn("2", st["ci_wait"])

    def test_gate_waits_for_ci_after_settling(self):
        self.prs = [pr(1)]
        self.waiting(1)
        st = self.gate(lambda p, n, b, s: ("new", None))
        self.assertEqual((self.merged, st["ci_wait"]["1"]["sha"]), ([], "new"))

    def test_gate_reruns_refused_checks_even_when_main_is_red(self):
        self.prs = [pr(1)]
        self.waiting(1)
        self.state["p"]["main_red"] = dict(since=time.time(), names=["ci"], jobs=[])
        ap.save_state(self.state)
        asked = []
        with mock.patch.object(ap, "ci_status", lambda *a: ("fail", [dict(name="ci", url="")])), \
             mock.patch.object(ap, "track_main_ci", lambda st, p: False), \
             mock.patch.object(ap, "rerun_refused", lambda p, n, w, f: asked.append(n) or True):
            ap.process_ci_waits(["p"])
        self.assertEqual(asked, ["1"])
        self.assertIn("1", ap.load_state()["p"]["ci_wait"])

    def test_gate_sends_code_conflict_to_review(self):
        self.prs = [pr(1)]
        self.waiting(1)
        st = self.gate(lambda p, n, b, s: (s, "conflicts in a.gd"))
        self.assertEqual((self.merged, st["ci_wait"]), ([], {}))
        self.assertIn("a.gd", st["ci_context"]["1"]["text"])


def item(n, issue, status="Todo", labels=("phase",), author="me", state="OPEN", slug="o/p", title=None):
    return dict(isArchived=False, fieldValueByName={"name": status} if status else None, content=dict(
        number=issue, title=title or f"Phase {n}: t{n}", state=state, author={"login": author},
        repository={"nameWithOwner": slug}, labels={"nodes": [{"name": l} for l in labels]}))


class Board(DriverBase):
    """Recorded board responses; the repository with the spec files is real."""

    def setUp(self):
        super().setUp()
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())) / "p"
        ap.CFG["project_opts"] = {"p": {"board": 2}}
        self.nodes = [item(9, 90), item(5, 50, labels=("phase", "parked")), item(3, 30), item(7, 70)]
        self.fail = False
        (self.repo / "docs/roadmap").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.spec(3, 5, 9)
        self.real_run = subprocess.run
        for k, v in (("PROJECTS_DIR", self.repo.parent), ("_BOARD", {}),
                     ("repo_info", lambda p: (self.repo, "o/p", "main"))):
            m = mock.patch.object(ap, k, v)
            m.start()
            self.addCleanup(m.stop)
        m = mock.patch.object(ap.subprocess, "run", self.fake_run)
        m.start()
        self.addCleanup(m.stop)

    def git(self, *a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=self.repo, check=True,
                       capture_output=True)

    def spec(self, *phases):
        for n in phases:
            (self.repo / f"docs/roadmap/phase-{n}.md").write_text(f"# Phase {n} - spec text {n}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def fake_run(self, cmd, **k):
        if cmd[0] != "gh":
            return self.real_run(cmd, **k)
        if self.fail:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="HTTP 502")
        page = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": self.nodes}
        return types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
            {"data": {"user": {"projectV2": {"items": page}}}}))

    def test_next_phase_is_the_top_ready_one_with_a_spec(self):
        rows = ap.next_phases("p", "main")  # 5 is parked, 7 has no spec
        self.assertEqual([(r["phase"], r["issue"], p) for r, p in rows],
                         [("9", 90, "docs/roadmap/phase-9.md"), ("3", 30, "docs/roadmap/phase-3.md")])

    def test_phase_ids_with_letters(self):
        self.nodes = [item("A71", 71), item("11b", 11), item("A9", 19), item(9, 90), item("AB1", 1), item("A", 2)]
        self.spec("A71", "11b", "A9", "AB1", "A")
        self.assertEqual([(r["phase"], p) for r, p in ap.next_phases("p", "main")],  # A9 and 9 stay apart
                         [(i, f"docs/roadmap/phase-{i}.md") for i in ("A71", "11b", "A9", "9")])
        self.assertIn("Phase A71: tA71 (docs/roadmap/phase-A71.md, issue #71)", ap.board_rule("p", "main", "implement"))

    def test_sync_runs_only_when_a_spec_has_no_issue(self):
        ap.CFG["project_opts"]["p"]["board_sync"] = ["sync"]
        ran = []
        with mock.patch.object(ap.compat, "run", lambda cmd, **k: ran.append(cmd) or types.SimpleNamespace(returncode=0)), \
                mock.patch.object(ap, "ensure_worktree", lambda *a: self.repo), \
                mock.patch.object(ap, "sh", lambda *a, **k: ""), mock.patch.object(ap, "log", lambda m: None):
            ap.sync_board("p", "main")
            self.assertEqual(ran, [])
            self.spec("A71", 11)
            ap.sync_board("p", "main")
        self.assertEqual(ran, [["sync"]])

    def test_only_the_owners_open_phase_issues_count(self):
        bad = [item(1, 1, author="stranger"), item(1, 2, labels=()), item(1, 3, state="CLOSED"),
               item(1, 4, slug="o/other"), item(1, 5, title="Follow-ups"), dict(isArchived=False, content=None)]
        self.assertEqual(ap.parse_board(bad, "o/p", "me"), [])
        self.assertFalse(ap.parse_board([item(1, 6, status="Done")], "o/p", "me")[0]["ready"])

    def test_precheck_reads_the_specs_in_board_order(self):
        seen = []
        with mock.patch.object(ap, "helper", lambda t, p, data="": seen.append(data) or "x\nPENDING: Phase 9: t9"), \
                mock.patch.object(ap, "sh", lambda cmd, cwd=None, check=True:
                                  self.real_run(cmd, cwd=cwd, capture_output=True, text=True).stdout.strip()), \
                mock.patch.object(ap, "in_flight_prs", lambda p: []), mock.patch.object(ap, "claims", None), \
                mock.patch.object(ap, "AP", Path(ap.__file__).parent):
            self.assertTrue(ap.has_pending_step("p"))
        self.assertLess(seen[0].index("spec text 9"), seen[0].index("spec text 3"))
        self.assertNotIn("spec text 5", seen[0])

    def test_hash_follows_order_and_specs(self):
        def h():
            ap._BOARD.clear()
            return ap.roadmap_hash("p", "main")
        first = h()
        self.assertEqual(first, h())
        self.nodes.reverse()
        moved = h()
        self.assertNotEqual(first, moved)
        self.spec(11)
        self.assertNotEqual(moved, h())

    def test_api_failure_starts_nothing(self):
        args = types.SimpleNamespace(project=None, mode=None, force=False)
        self.assertEqual(ap.choose_work(self.state, args)[:2], ("p", "implement"))
        ap._BOARD.clear()
        self.fail = True
        self.assertIsNone(ap.choose_work(self.state, args))
        with self.assertRaises(ap.BoardError):
            ap.board_phases("p")

    def test_prompt_lists_the_order(self):
        rule = ap.board_rule("p", "main", "implement")
        self.assertLess(rule.index("Phase 9: t9"), rule.index("Phase 3: t3"))
        self.assertIn("issue #90", rule)


class BillingBypass(unittest.TestCase):
    BILLING = "The job was not started because recent account payments have failed or your spending limit needs to be increased."

    def status(self, until, notes):
        """ci_status of a PR with one failed check per entry of notes ({job id: failure annotations})."""
        checks = [dict(__typename="CheckRun", name=j, status="COMPLETED", conclusion="FAILURE",
                       detailsUrl=f"https://x/actions/runs/9/job/{j}") for j in notes]
        def sh(cmd, **kw):
            if cmd[1] == "pr":
                return json.dumps(dict(headRefOid="s", state="OPEN", statusCheckRollup=checks))
            return json.dumps(notes[cmd[2].split("/")[-2]])
        with mock.patch.object(ap, "sh", sh), mock.patch.object(ap, "log", lambda m: None), \
             mock.patch.object(ap, "repo_info", lambda p: (None, "o/p", "main")), \
             mock.patch.dict(ap.CFG, ci_billing_bypass_until=until):
            res, failed = ap.ci_status("p", 1, "s", 0)
        return res, [c["name"] for c in failed]

    def test_never_started_jobs_pass_until_the_date(self):
        self.assertEqual(self.status("2999-01-01", {"1": [self.BILLING]}), ("pass", []))
        self.assertEqual(self.status("2000-01-01", {"1": [self.BILLING]}), ("fail", ["1"]))
        self.assertEqual(self.status(None, {"1": [self.BILLING]}), ("fail", ["1"]))

    def test_real_failures_still_block(self):
        self.assertEqual(self.status("2999-01-01", {"1": [self.BILLING], "2": ["Process completed with exit code 1."]}),
                         ("fail", ["2"]))
        self.assertEqual(self.status("2999-01-01", {"1": []}), ("fail", ["1"]))

    def test_bad_date_is_off(self):
        for bad in ("never", "2999/01/01", 2999):
            self.assertEqual(self.status(bad, {"1": [self.BILLING]}), ("fail", ["1"]))

    def main(self, notes):
        """(main_ci, main_red afterwards) for a branch known red in job `old`, newest run failing per notes."""
        def sh(cmd, **kw):
            if cmd[1:3] == ["run", "list"]:
                return json.dumps([dict(databaseId=9, workflowName="CI", conclusion="failure")])
            if cmd[1:3] == ["run", "view"]:
                return json.dumps(dict(jobs=[dict(name=j, conclusion="failure", url=f"https://x/actions/runs/9/job/{j}")
                                             for j in notes]))
            return json.dumps(notes[cmd[2].split("/")[-2]])
        st = {"main_red": dict(since=0, names=["old"], jobs=[])}
        with mock.patch.object(ap, "sh", sh), mock.patch.object(ap, "log", lambda m: None), \
             mock.patch.object(ap, "repo_info", lambda p: (None, "o/p", "main")), \
             mock.patch.dict(ap._MAIN_CI, clear=True):
            ap.track_main_ci(st, "p")
            return ap.main_ci("p"), st["main_red"]["names"], ap.main_fix_due({"p": st}, "p") if not ap.main_ci("p") else "due"

    def test_refused_main_run_changes_nothing(self):
        self.assertEqual(self.main({"1": [self.BILLING]}), (None, ["old"], None))

    def test_real_main_failure_is_red(self):
        failed, names, _ = self.main({"1": [self.BILLING], "2": ["exit code 1"]})
        self.assertEqual(([j["name"] for j in failed], names), (["2"], ["2"]))

    def test_refused_checks_are_rerun_hourly(self):
        calls, notes = [], {"1": [self.BILLING], "2": ["exit code 1"]}
        def sh(cmd, **kw):
            return json.dumps(notes[cmd[2].split("/")[-2]])
        def run(cmd, **kw):
            calls.append(cmd[3])
            return types.SimpleNamespace(returncode=0, stderr="")
        bad = [dict(name=j, url=f"https://x/actions/runs/9/job/{j}") for j in notes]
        with mock.patch.object(ap.subprocess, "run", run), mock.patch.object(ap, "sh", sh), mock.patch.object(ap, "log", lambda m: None), \
             mock.patch.object(ap, "repo_info", lambda p: (None, "o/p", "main")):
            w = dict(sha="s", since=0)
            self.assertTrue(ap.rerun_refused("p", 1, w, bad[:1]))
            self.assertTrue(ap.rerun_refused("p", 1, w, bad[:1]))
            self.assertFalse(ap.rerun_refused("p", 1, w, bad))
        self.assertEqual(calls, ["9"])


class Turns(DriverBase):
    """Two projects: p has a review queue, q has none."""

    def setUp(self):
        super().setUp()
        ap.CFG["projects"] = ["p", "q"]
        m = mock.patch.object(ap, "open_prs", lambda proj, **k: list(self.prs) if proj == "p" else [])
        m.start()
        self.addCleanup(m.stop)
        self.prs = [pr(1), pr(2), pr(3), pr(4)]

    def ran(self, *rows):
        import json
        ap.RUNS_F.write_text("".join(json.dumps(dict(project=p, mode=m, ts=i, marker="FIXED")) + "\n"
                                     for i, (p, m) in enumerate(rows, 1)))

    def next(self, **k):
        work = ap.choose_work(self.state, self.args, **k)
        return work and work[:2]

    def test_turns_alternate(self):
        self.ran(("q", "implement"), ("p", "review"))
        self.assertEqual(self.next(), ("q", "implement"))
        self.ran(("p", "review"), ("q", "implement"))
        self.assertEqual(self.next(), ("p", "review"))

    def test_config_order_without_history(self):
        self.assertEqual(self.next(), ("p", "review"))

    def test_gate_rows_are_not_turns(self):
        self.ran(("q", "implement"), ("p", "review"), ("q", "gate"))
        self.assertEqual(self.next(), ("q", "implement"))

    def test_idle_project_passes_its_turn(self):
        self.ran(("q", "implement"), ("p", "review"))
        with mock.patch.object(ap, "exhausted", lambda s, proj, *a: proj == "q"):
            self.assertEqual(self.next(), ("p", "review"))

    def test_short_budget_reviews_only(self):
        self.ran(("q", "implement"), ("p", "review"))
        self.assertEqual(self.next(reviews_only=True), ("p", "review"))
        self.prs = []
        self.assertIsNone(self.next(reviews_only=True))


class Lanes(Turns):
    """A project locked by another lane (another process) is skipped everywhere."""

    def other_lane_runs(self, proj):
        (ap.AP / "locks").mkdir(exist_ok=True)
        f = open(ap.AP / "locks" / f"{proj}.lock", "w")  # a separate open file = a separate lock holder
        compat.lock(f, block=False)
        self.addCleanup(f.close)

    def test_busy_project_skipped(self):
        self.assertEqual(self.next(), ("p", "review"))
        self.other_lane_runs("p")
        self.assertEqual(ap.free_projects(["p", "q"]), ["q"])
        self.assertEqual(self.next(), ("q", "implement"))
        self.assertFalse(ap.take_project("p"))

    def test_own_lock_is_released(self):
        self.assertTrue(ap.take_project("p"))
        ap.drop_project("p")
        self.assertEqual(ap.free_projects(["p"]), ["p"])

    def test_usage_read_shared_between_lanes(self):
        calls = []
        with mock.patch.object(ap, "fetch_usage", lambda: calls.append(1) or {"u5": len(calls)}):
            self.assertEqual(ap.fetch_usage_retry(), {"u5": 1})
            self.assertEqual(ap.fetch_usage_retry(), {"u5": 1})  # the other lane reuses the fresh read
            self.assertEqual(ap.fetch_usage_retry(fresh=True), {"u5": 2})  # after a run: always fetched
            self.assertEqual(ap.fetch_usage_retry(), {"u5": 2})
            with mock.patch.object(ap, "USAGE_CACHE_S", 0):
                self.assertEqual(ap.fetch_usage_retry(), {"u5": 3})

    def test_selfreview_stops_extra_lanes(self):
        self.assertFalse(ap._selfreview_running())
        self.other_lane_runs(ap.SELF)
        self.assertTrue(ap._selfreview_running())

    def test_book_lock_reentrant_per_process(self):
        ap.book_acquire()
        ap.book_acquire()  # no deadlock: held already
        ap.book_release()
        ap.book_release()


class Compat(unittest.TestCase):
    def test_timeout_ends_the_run(self):
        with tempfile.TemporaryDirectory() as td:
            pid = Path(td) / "pid"
            child = "import time; time.sleep(60)"
            parent = ("import subprocess, sys, pathlib; p = subprocess.Popen([sys.executable, '-c', sys.argv[2]]); "
                      "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); p.wait()")
            t0 = time.time()
            with self.assertRaises(subprocess.TimeoutExpired):
                compat.run([sys.executable, "-c", parent, str(pid), child], timeout=5, stdin=subprocess.DEVNULL)
            self.assertLess(time.time() - t0, 30)
            if compat.WINDOWS:  # the grandchild is gone too
                out = subprocess.run(["tasklist", "/NH", "/FI", f"PID eq {pid.read_text()}"], capture_output=True).stdout
                self.assertNotIn(pid.read_bytes(), out)
            else:
                import os
                os.kill(int(pid.read_text()), 9)

    def test_input_and_output(self):
        r = compat.run([sys.executable, "-X", "utf8", "-c", "import sys; print(sys.stdin.read())"], timeout=60,
                       input="a \u2014 b", capture_output=True, encoding="utf-8")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "a \u2014 b"))

    def test_blocking_lock_waits(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = open(Path(td) / "l", "w"), open(Path(td) / "l", "w")
            compat.lock(a)
            with self.assertRaises(BlockingIOError):
                compat.lock(b, block=False)
            import threading
            threading.Timer(0.5, a.close).start()
            t0 = time.time()
            compat.lock(b)
            self.assertGreater(time.time() - t0, 0.3)
            b.close()


class LaneGate(unittest.TestCase):
    def test_off_lane_exits_before_work(self):
        with mock.patch.object(sys, "argv", ["autopilot.py", "--lane", "2"]), \
                mock.patch.dict(ap.CFG, {"lanes": 1}), mock.patch.object(ap, "tick") as t:
            ap.main()
        t.assert_not_called()
        ap.LANE = 1


class Checkpoint(unittest.TestCase):
    def test_unfinished_work_is_committed(self):
        with tempfile.TemporaryDirectory() as td:
            g = lambda *a: subprocess.run(["git", *a], cwd=td, check=True, capture_output=True, text=True).stdout.strip()
            g("init", "-q", "-b", "main"); g("config", "user.email", "t@example.com"); g("config", "user.name", "t")
            g("commit", "-q", "--allow-empty", "-m", "c"); g("checkout", "-q", "--detach")
            (Path(td) / "f").write_text("x")
            self.assertEqual(ap.checkpoint(td, "0123456789"), "autopilot/held-01234567")
            self.assertEqual((g("status", "--porcelain"), g("show", "HEAD:f")), ("", "x"))


if __name__ == "__main__":
    unittest.main()
