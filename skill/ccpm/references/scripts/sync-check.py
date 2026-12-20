#!/usr/bin/env python3
"""Full sync check: local epic files <-> GitHub issues (`/pm sync`).

    sync-check.py [--repo OWNER/REPO] [--ref REF | --worktree] [--apply] [--ignore N ...]

Reads every epic/task file of the epics dir (`specs/epics` if it exists, else
`.claude/epics`), reads all issues of the repo once, and reports:

  (a) local open, GitHub closed
  (b) local closed, GitHub open
  (c) open GitHub issues with no local file
  (d) local files whose issue does not exist
  (e) epic issues still open whose task issues (label epic:<name>) are all closed

Exit 0: nothing to do. Exit 1: gaps found. Exit 2: the check could not run.

Files are read from a git ref (default origin/<default branch>, after a fetch),
or from the working tree with --worktree. --apply works only with --worktree:
it fixes (a) (frontmatter `status:` and `updated:` only) and creates the files
of (c). It never touches (b), (d), (e) and never writes to GitHub.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

DEFAULT_CLOSED = {"closed", "completed", "complete", "done", "livrée"}
SKIP_NAMES = {"github-mapping.md", "README.md"}
SKIP_DIRS = {"updates", "archived"}
ISSUE_URL = re.compile(r"/issues/(\d+)\b")


class SyncError(Exception):
    pass


def run(args, cwd=None):
    r = subprocess.run(args, capture_output=True, text=True, cwd=cwd)
    if r.returncode:
        raise SyncError(f"{' '.join(args[:3])}: {r.stderr.strip()[:200]}")
    return r.stdout


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- local files ---------------------------------------------------------

def split_frontmatter(text):
    """Return (list of frontmatter lines, index of closing --- line) or (None, None)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], i
    return None, None


def parse_frontmatter(text):
    fm, _ = split_frontmatter(text)
    out = {}
    for line in fm or []:
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip("\"'")
    return out


class Source:
    """Where local files are read from: a git ref or the working tree."""

    def __init__(self, root, ref=None):
        self.root, self.ref = root, ref

    def isdir(self, rel):
        if self.ref:
            return bool(run(["git", "ls-tree", "--name-only", self.ref, rel + "/"], self.root).strip())
        return os.path.isdir(os.path.join(self.root, rel))

    def files(self, rel):
        """Relative paths of all .md files under rel."""
        if self.ref:
            out = run(["git", "ls-tree", "-r", "--name-only", self.ref, "--", rel], self.root)
            return [p for p in out.splitlines() if p.endswith(".md")]
        found = []
        for d, _, names in os.walk(os.path.join(self.root, rel)):
            for n in names:
                if n.endswith(".md"):
                    found.append(os.path.relpath(os.path.join(d, n), self.root))
        return sorted(found)

    def read(self, rel):
        if self.ref:
            return run(["git", "show", f"{self.ref}:{rel}"], self.root)
        with open(os.path.join(self.root, rel), encoding="utf-8") as f:
            return f.read()


def find_epics_dir(src, explicit):
    if explicit:
        return explicit.strip("/")
    for cand in ("specs/epics", ".claude/epics"):
        if src.isdir(cand):
            return cand
    raise SyncError("no epics dir (specs/epics or .claude/epics); use --epics-dir")


def is_closed(status, closed_words):
    """A status is closed when it, or its first word, is a closed word (`livrée (déployée le ...)`)."""
    words = re.split(r"[\s(,;:]+", status.strip())
    return status in closed_words or (words[0] in closed_words)


def local_files(src, epics_dir, closed_words):
    """Map issue number -> dict(path, epic, is_epic, status, closed)."""
    out = {}
    for path in src.files(epics_dir):
        parts = path[len(epics_dir):].strip("/").split("/")
        if len(parts) != 2:
            continue
        epic, name = parts
        if name in SKIP_NAMES or name.endswith("-analysis.md") or any(p in SKIP_DIRS for p in parts):
            continue
        fm = parse_frontmatter(src.read(path))
        m = ISSUE_URL.search(fm.get("github", ""))
        if not m:
            continue
        status = fm.get("status", "").lower()
        out[int(m.group(1))] = {
            "path": path, "epic": epic, "is_epic": name == "epic.md",
            "status": status, "closed": is_closed(status, closed_words),
        }
    return out


# ---- classification ------------------------------------------------------

def labels_of(issue):
    return [l["name"] if isinstance(l, dict) else l for l in issue.get("labels", [])]


def epic_name(issue):
    for l in labels_of(issue):
        if l.startswith("epic:"):
            return l[5:]
    return None


def classify(local, issues, ignore):
    by_num = {i["number"]: i for i in issues}
    rep = {"a": [], "b": [], "c": [], "d": [], "e": []}
    for n, f in sorted(local.items()):
        if n in ignore:
            continue
        i = by_num.get(n)
        if i is None:
            rep["d"].append({"number": n, "path": f["path"]})
        elif i["state"] == "CLOSED" and not f["closed"]:
            rep["a"].append({"number": n, "path": f["path"], "status": f["status"],
                             "state_reason": i.get("stateReason") or ""})
        elif i["state"] == "OPEN" and f["closed"]:
            rep["b"].append({"number": n, "path": f["path"], "status": f["status"]})
    for n, i in sorted(by_num.items()):
        if i["state"] == "OPEN" and n not in local and n not in ignore:
            rep["c"].append({"number": n, "title": i["title"], "labels": labels_of(i)})
    for n, i in sorted(by_num.items()):
        lab = labels_of(i)
        name = epic_name(i)
        if i["state"] != "OPEN" or "epic" not in lab or not name or n in ignore:
            continue
        tasks = [t for t in issues if t["number"] != n and f"epic:{name}" in labels_of(t)
                 and "epic" not in labels_of(t)]
        if tasks and all(t["state"] == "CLOSED" for t in tasks):
            rep["e"].append({"number": n, "epic": name, "tasks": len(tasks)})
    return rep


# ---- apply ---------------------------------------------------------------

def set_frontmatter(text, key, value):
    """Set `key: value` inside the frontmatter only; each key stays on its own line."""
    fm, end = split_frontmatter(text)
    if fm is None:
        return text
    lines = text.split("\n")
    for i in range(1, end):
        if re.match(rf"^{re.escape(key)}:", lines[i]):
            lines[i] = f"{key}: {value}"
            return "\n".join(lines)
    lines.insert(end, f"{key}: {value}")
    return "\n".join(lines)


def quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def new_file(issue, repo, epic, now):
    lab = labels_of(issue)
    blocked = [l for l in lab if l.lower().startswith("blocked")]
    fm = [
        "---",
        f"name: {quote(issue['title'])}",
        "status: open",
        f"epic: {epic}",
        f"created: {issue.get('createdAt') or now}",
        f"updated: {now}",
        f"github: https://github.com/{repo}/issues/{issue['number']}",
        "depends_on: []",
    ]
    if blocked:
        fm.append(f"blocked: [{', '.join(blocked)}]")
    fm.append(f"source: fichier créé depuis l'issue GitHub (pm sync, {now[:10]})")
    fm.append("---")
    return "\n".join(fm) + f"\n\n# {issue['title']}\n\n{(issue.get('body') or '').strip()}\n"


def apply_changes(root, epics_dir, rep, local, issues, repo, orphan_epic, now):
    done, skipped = [], []
    for a in rep["a"]:
        path = os.path.join(root, a["path"])
        with open(path, encoding="utf-8") as f:
            text = f.read()
        status = "completed" if local[a["number"]]["is_epic"] else "closed"
        new = set_frontmatter(set_frontmatter(text, "status", status), "updated", now)
        if new == text:
            skipped.append(f"#{a['number']}: no frontmatter in {a['path']}")
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
        done.append(f"#{a['number']}: {a['path']} -> status: {status}")
    by_num = {i["number"]: i for i in issues}
    for c in rep["c"]:
        issue = by_num[c["number"]]
        name = epic_name(issue)
        if name and "epic" in labels_of(issue):
            rel, epic = f"{epics_dir}/{name}/epic.md", name
        elif name:
            rel, epic = f"{epics_dir}/{name}/{issue['number']}.md", name
        else:
            rel, epic = f"{epics_dir}/{orphan_epic}/{issue['number']}.md", orphan_epic
        path = os.path.join(root, rel)
        if os.path.exists(path):
            skipped.append(f"#{c['number']}: {rel} exists, not overwritten")
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_file(issue, repo, epic, now))
        done.append(f"#{c['number']}: created {rel}")
    return done, skipped


# ---- main ----------------------------------------------------------------

def render(rep):
    lines = []
    titles = {
        "a": "(a) local open, GitHub closed",
        "b": "(b) local closed, GitHub open  [decision for the human]",
        "c": "(c) open GitHub issue, no local file",
        "d": "(d) local file, issue does not exist  [decision for the human]",
        "e": "(e) epic open, all task issues closed  [decision for the human]",
    }
    for k in "abcde":
        lines.append(f"{titles[k]}: {len(rep[k])}")
        for x in rep[k]:
            if k == "a":
                lines.append(f"  #{x['number']} {x['path']} (status: {x['status']}, GitHub: {x['state_reason'] or 'CLOSED'})")
            elif k == "b":
                lines.append(f"  #{x['number']} {x['path']} (status: {x['status']})")
            elif k == "c":
                lines.append(f"  #{x['number']} {x['title']} [{', '.join(x['labels'])}]")
            elif k == "d":
                lines.append(f"  #{x['number']} {x['path']}")
            else:
                lines.append(f"  #{x['number']} epic:{x['epic']} ({x['tasks']} tasks closed)")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--repo")
    p.add_argument("--root", default=".", help="repository directory (default: cwd)")
    p.add_argument("--epics-dir")
    p.add_argument("--ref", help="git ref to read (default origin/<default branch>)")
    p.add_argument("--worktree", action="store_true", help="read the working tree")
    p.add_argument("--no-fetch", action="store_true")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--ignore", type=int, action="append", default=[])
    p.add_argument("--closed-word", action="append", default=[])
    p.add_argument("--orphan-epic", default="hors-epic")
    p.add_argument("--issues-json", help="saved issue list, instead of calling gh")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    a = p.parse_args(argv)
    try:
        if a.apply and not a.worktree:
            raise SyncError("--apply needs --worktree (run it in a new worktree, never on a ref)")
        root = os.path.abspath(a.root)
        ref = None
        if not a.worktree:
            ref = a.ref
            if not ref:
                if not a.no_fetch:
                    run(["git", "fetch", "origin", "-q"], root)
                head = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root).strip()
                ref = head
        src = Source(root, ref)
        epics_dir = find_epics_dir(src, a.epics_dir)
        closed = DEFAULT_CLOSED | {w.lower() for w in a.closed_word}
        local = local_files(src, epics_dir, closed)
        repo = a.repo
        if a.issues_json:
            with open(a.issues_json, encoding="utf-8") as f:
                issues = json.load(f)
        else:
            repo = repo or run(["gh", "repo", "view", "--json", "nameWithOwner",
                                "--jq", ".nameWithOwner"], root).strip()
            issues = json.loads(run(["gh", "issue", "list", "--repo", repo, "--state", "all",
                                     "--limit", "5000", "--json",
                                     "number,state,stateReason,title,labels,body,createdAt,updatedAt"]))
        repo = repo or "OWNER/REPO"
        ignore = set(a.ignore)
        rep = classify(local, issues, ignore)
        applied = {"done": [], "skipped": []}
        if a.apply:
            done, skipped = apply_changes(root, epics_dir, rep, local, issues, repo,
                                          a.orphan_epic, now_utc())
            applied = {"done": done, "skipped": skipped}
    except (SyncError, OSError, json.JSONDecodeError) as e:
        print(f"sync-check: {e}", file=sys.stderr)
        return 2
    remaining = len(rep["b"]) + len(rep["d"]) + len(rep["e"])
    if not a.apply:
        remaining += len(rep["a"]) + len(rep["c"])
    else:
        remaining += len(applied["skipped"])
    if a.json:
        print(json.dumps({"epics_dir": epics_dir, "ref": ref, "report": rep, "applied": applied},
                         ensure_ascii=False, indent=2))
    else:
        print(f"epics dir: {epics_dir} ({'worktree' if a.worktree else ref}); "
              f"{len(local)} local files, {len(issues)} issues")
        print(render(rep))
        for line in applied["done"]:
            print(f"APPLIED {line}")
        for line in applied["skipped"]:
            print(f"SKIPPED {line}")
        print("Nothing to do." if not remaining else "Gaps found.")
    return 1 if remaining else 0


if __name__ == "__main__":
    sys.exit(main())
