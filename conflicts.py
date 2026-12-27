"""Settle the mechanical merge conflicts of an autopilot PR without a model run.

Every phase PR edits the same generated files, so each merge used to put every other open PR in
conflict. resolve() merges the default branch into the PR branch, settles those by rule,
regenerates the generated files and pushes. Anything else is refused, for a review run to handle.
Configured per project: project_opts.<proj>.auto_resolve = {"generated": [...], "keyed": [...],
"commands": [[...]]}. "keyed" lists CSV files with one row per key in the first column (translation
catalogs): their conflicts are settled row by row.
"""
import csv, subprocess
from pathlib import Path

import compat

class Refused(Exception):
    """This conflict needs a person or a review run."""


def git(cwd, *args, ok=(0,), timeout=600):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode not in ok:
        raise Refused(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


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


def resolve(repo, wt, default, branch, sha, opts, push=True):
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
        other = [p for p in bad if p not in keyed and not is_generated(p)]
        if other:
            raise Refused("conflicts in " + ", ".join(other[:8]))
        for p in bad:
            if p in keyed:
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
        git(wt, "commit", "-q", "-m", f"Merge {default} into {branch}\n\nKeyed catalogs and generated files "
            "settled by the autopilot driver.")
        new = git(wt, "rev-parse", "HEAD").stdout.strip()
        if push:  # never forced: a branch that moved meanwhile refuses the push
            git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return new
    except (Refused, OSError, subprocess.SubprocessError) as e:
        git(wt, "reset", "--hard", "-q")
        raise e if isinstance(e, Refused) else Refused(str(e)[:300])
