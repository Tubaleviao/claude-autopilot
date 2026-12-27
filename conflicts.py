"""Settle the mechanical merge conflicts of an autopilot PR without a model run.

Every phase PR edits the same two places of the roadmap (the "Phases ... are done" line and the
priority table) and the same generated files, so each merge used to put every other open PR in
conflict. resolve() merges the default branch into the PR branch, settles those by rule,
regenerates the generated files and pushes. Anything else is refused, for a review run to handle.
Configured per project: project_opts.<proj>.auto_resolve = {"generated": [...], "keyed": [...],
"commands": [[...]]}. "keyed" lists CSV files with one row per key in the first column (translation
catalogs): their conflicts are settled row by row.
"""
import csv, re, subprocess, tempfile
from pathlib import Path

import compat

ROW = re.compile(r"^\|\s*\d+\s*\|\s*([^|\s]+)\s*\|(.*)\|\s*$")
DONE = re.compile(r"^(Phases )(.+?)( are done\b.*)$")


class Refused(Exception):
    """This conflict needs a person or a review run."""


def git(cwd, *args, ok=(0,), timeout=600):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode not in ok:
        raise Refused(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def _split(text):
    """(lines, index of the done line, (start, end) of the priority table's rows)."""
    lines = text.splitlines()
    done = [i for i, l in enumerate(lines) if DONE.match(l)]
    rows = [i for i, l in enumerate(lines) if ROW.match(l)]
    if len(done) != 1 or not rows or rows != list(range(rows[0], rows[-1] + 1)):
        raise Refused("roadmap index is not one done line and one priority table")
    return lines, done[0], (rows[0], rows[-1] + 1)


def _apply(base, branch, main, what):
    """main's list with the branch's additions and removals (against base) applied to it."""
    if len(set(base)) != len(base) or len(set(branch)) != len(branch) or len(set(main)) != len(main):
        raise Refused(f"duplicate entry in the {what}")
    out = [x for x in main if x in branch or x not in base]
    return out + [x for x in branch if x not in base and x not in main]


def merge_roadmap(base, branch, main):
    """Three-way merge of the roadmap: index lines by rule, the rest by `git merge-file`."""
    parts = [_split(t) for t in (base, branch, main)]
    done = [DONE.match(l[d]) for l, d, _ in parts]
    phases = _apply(*[[x.strip() for x in m[2].split(",")] for m in done], "done line")
    done_line = done[2][1] + ", ".join(phases) + done[2][3]
    tables = []
    for lines, _, (a, b) in parts:
        rows = [ROW.match(l) for l in lines[a:b]]
        tables.append([(m[1], m[2].strip()) for m in rows])
    b_rows, p_rows, m_rows = tables
    if [r for r in p_rows if r not in b_rows] or [r for r in b_rows if r in p_rows] != p_rows:
        raise Refused("the branch adds, edits or reorders priority rows")
    gone = {r[0] for r in b_rows} - {r[0] for r in p_rows}
    keep = [r for r in m_rows if r[0] not in gone]
    table = [f"| {i} | {n} | {t} |" for i, (n, t) in enumerate(keep, 1)]
    texts = []
    for lines, d, (a, b) in parts:  # the same settled index in all three: only other edits can conflict
        new = lines[:a] + table + lines[b:]
        new[d if d < a else d + len(table) - (b - a)] = done_line
        texts.append("\n".join(new) + "\n")
    with tempfile.TemporaryDirectory() as td:
        names = [Path(td) / n for n in ("branch", "base", "main")]
        for p, t in zip(names, (texts[1], texts[0], texts[2])):
            p.write_bytes(t.encode())  # not write_text: it writes CRLF on Windows
        r = subprocess.run(["git", "merge-file", "-p", *map(str, names)], capture_output=True, text=True)
    if r.returncode:
        raise Refused("roadmap also conflicts outside the index")
    return r.stdout


def _records(text):
    """(header, [(key, raw record)]) of a CSV text; a quoted field may span lines."""
    recs, cur = [], ""
    for line in text.splitlines(keepends=True):
        cur += line
        if cur.count('"') % 2 == 0:
            recs.append(cur)
            cur = ""
    if cur:
        recs.append(cur)
    recs = [r if r.endswith("\n") else r + "\n" for r in recs if r.strip()]
    if not recs:
        return "", []
    rows = [(next(csv.reader([r.rstrip("\r\n")]), [""])[0], r) for r in recs[1:]]
    if len({k for k, _ in rows}) != len(rows):
        raise Refused("keyed file has duplicate keys")
    return recs[0], rows


def merge_keyed(base, branch, main):
    """Three-way merge of a keyed CSV, row by row: main's order, rows new on the branch placed after
    the row before them on the branch. A row both sides changed differently is refused."""
    (hb, b), (ho, o), (ht, t) = _records(base), _records(branch), _records(main)
    if not ho == ht == (hb or ht):
        raise Refused("keyed file header changed")
    b, o, t = dict(b), o, t
    od, td = dict(o), dict(t)
    out = {}
    for k in list(td) + [k for k in od if k not in td] + [k for k in b if k not in od and k not in td]:
        x, y, z = b.get(k), od.get(k), td.get(k)
        if y == z:
            v = y
        elif y == x:
            v = z
        elif z == x:
            v = y
        else:
            raise Refused(f"keyed row {k} changed on both sides")
        if v is not None:
            out[k] = v
    order = [k for k in td if k in out]
    prev = None
    for k, _ in o:
        if k in out and k not in order:
            order.insert(order.index(prev) + 1 if prev in order else len(order), k)
        if k in order:
            prev = k
    return ht + "".join(out[k] for k in order)


def conflicts(repo, default, branch):
    """True when origin/<branch> does not merge cleanly with origin/<default>. Fetches both."""
    git(repo, "fetch", "-q", "origin", default, branch)
    return git(repo, "merge-tree", "--write-tree", f"origin/{default}", f"origin/{branch}", ok=(0, 1)).returncode == 1


def resolve(repo, wt, default, branch, sha, roadmap, opts, push=True):
    """Merge origin/<default> into the PR branch and push; return the new head sha or raise Refused."""
    generated = opts.get("generated", [])
    keyed = opts.get("keyed", [])

    def is_generated(p):
        return any(p == g or (g.endswith("/") and p.startswith(g)) for g in generated)

    git(repo, "fetch", "-q", "origin", default, branch)
    if git(repo, "rev-parse", f"origin/{branch}").stdout.strip() != sha:
        raise Refused("the branch head moved")
    if not Path(wt).exists():
        git(repo, "worktree", "add", "-f", "--detach", str(wt), sha)
    git(wt, "reset", "--hard", "-q")  # also ends a merge that an earlier refusal left behind
    git(wt, "clean", "-fdq")
    git(wt, "checkout", "-q", "--detach", sha)
    try:
        git(wt, "merge", "--no-commit", "--no-ff", f"origin/{default}", ok=(0, 1))
        bad = git(wt, "diff", "--name-only", "--diff-filter=U").stdout.split("\n")[:-1]
        other = [p for p in bad if p != roadmap and p not in keyed and not is_generated(p)]
        if other:
            raise Refused("conflicts in " + ", ".join(other[:8]))
        for p in bad:
            if p == roadmap:
                sides = [git(wt, "show", f":{n}:{p}").stdout for n in (1, 2, 3)]
                (Path(wt) / p).write_bytes(merge_roadmap(*sides).encode())
            elif p in keyed:
                sides = [git(wt, "show", f":{n}:{p}", ok=(0, 128)).stdout for n in (1, 2, 3)]
                (Path(wt) / p).write_bytes(merge_keyed(*sides).encode())
            else:
                git(wt, "checkout", "--theirs", "--", p)
            git(wt, "add", "--", p)
        for cmd in opts.get("commands", []):
            r = compat.run(cmd, cwd=wt, capture_output=True, text=True, timeout=600)
            if r.returncode:
                raise Refused(f"`{' '.join(cmd)}` failed: {(r.stderr or r.stdout).strip()[-300:]}")
        touched = (git(wt, "diff", "--name-only").stdout
                   + git(wt, "ls-files", "--others", "--exclude-standard").stdout).split("\n")[:-1]
        stray = [p for p in touched if not is_generated(p)]
        if stray:
            raise Refused("regenerating changed " + ", ".join(stray[:8]))
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", f"Merge {default} into {branch}\n\nRoadmap index, keyed catalogs and generated files "
            "settled by the autopilot driver.")
        new = git(wt, "rev-parse", "HEAD").stdout.strip()
        if push:  # never forced: a branch that moved meanwhile refuses the push
            git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return new
    except (Refused, OSError, subprocess.SubprocessError) as e:
        git(wt, "reset", "--hard", "-q")
        raise e if isinstance(e, Refused) else Refused(str(e)[:300])
