#!/usr/bin/env python3
"""Refuse to start work on a task issue whose preconditions are not met.

    deps-check.py <issue_number> [--repo OWNER/REPO]

Exit 0: every precondition is met, the task can start.
Exit 3: blocked. Each reason is printed on stdout, one per line.
Exit 2: the check could not run (gh error, bad arguments). Callers treat
        every non-zero exit as "do not start".

The check fails closed: a dependency it cannot resolve blocks the task.

Dependencies are read from GitHub, so the check works without a local clone:
  - the task file `depends_on:` frontmatter, at `<specs|.claude>/epics/<epic>/<N>.md`
    on the default branch;
  - the issue body: the `## Dependencies` / `## Dépendances` section, and lines
    such as "Depends on #N", "Dépend de : #N", "Blocked by #N", "après #N";
  - "Task K" / "Tâche K" in the dependencies section: the K-th task issue of the
    same `epic:` label, in issue-number order (the epic issue itself excluded).
Each dependency must be CLOSED or MERGED (a merged pull request), and so must its own dependencies (transitive).

The task itself is also blocked by a `blocked*` label, and by a human gate
written in the issue or task file ("sur ordre du fondateur", "founder approval",
"observer 7 jours", ...).
"""
import argparse
import base64
import json
import re
import subprocess
import sys

DEP_SECTION = re.compile(r"^#{2,3}\s*(dependencies|dépendances|depends on|prérequis)\s*$", re.I)
DEP_LINE = re.compile(
    r"\b(depends on|dépend de|blocked by|bloqué par|requires|après|after|attend|waits for)\b[^\n]*", re.I)
ISSUE_REF = re.compile(r"(?<![\w/])#(\d+)\b")
TASK_REF = re.compile(r"\b(?:task|tâche)\s+(\d+)\b", re.I)
HUMAN_GATE = re.compile(
    r"(sur (ordre|décision|accord) du fondateur|(ordre|décision|accord) (écrit )?du fondateur"
    r"|founder[- ](order|decision|approval|sign-?off)"
    r"|observer \d+ jours|\d+ jours d'observation|\d+ jours de (rapports|données|collecte|mesure)"
    r"|after \d+ days of|wait \d+ days)", re.I)
MAX_DEPTH = 6
SATISFIED_STATES = {"CLOSED", "MERGED"}  # a merged pull request is as done as a closed issue


class CheckError(Exception):
    pass


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode:
        raise CheckError(f"gh {' '.join(args[:3])}: {r.stderr.strip()[:200]}")
    return r.stdout


def default_repo():
    try:
        return gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()
    except CheckError as e:
        raise CheckError(f"no --repo and no GitHub origin here ({e})")


class Repo:
    def __init__(self, slug):
        self.slug = slug
        self._issues = {}
        self._tree = None
        self._epics = {}

    def issue(self, n):
        if n not in self._issues:
            raw = gh("issue", "view", str(n), "--repo", self.slug,
                     "--json", "number,state,title,body,labels")
            d = json.loads(raw)
            d["labels"] = [l["name"] for l in d["labels"]]
            self._issues[n] = d
        return self._issues[n]

    def task_file(self, n):
        """Text of the ccpm task file for issue n on the default branch, or ''."""
        if self._tree is None:
            branch = gh("repo", "view", self.slug, "--json", "defaultBranchRef",
                        "--jq", ".defaultBranchRef.name").strip()
            raw = gh("api", f"repos/{self.slug}/git/trees/{branch}?recursive=1")
            self._tree = [t["path"] for t in json.loads(raw)["tree"] if t["type"] == "blob"]
        pat = re.compile(rf"(^|/)(specs|\.claude)/epics/[^/]+/{n}\.md$")
        for path in self._tree:
            if pat.search(path):
                raw = gh("api", f"repos/{self.slug}/contents/{path}")
                return base64.b64decode(json.loads(raw)["content"]).decode("utf-8", "replace")
        return ""

    def epic_tasks(self, label):
        """Task issue numbers of an epic label, in issue-number order."""
        if label not in self._epics:
            raw = gh("issue", "list", "--repo", self.slug, "--state", "all", "--label", label,
                     "--limit", "500", "--json", "number,title")
            items = [i for i in json.loads(raw) if not re.match(r"\s*epic\b", i["title"], re.I)]
            self._epics[label] = sorted(i["number"] for i in items)
        return self._epics[label]


def frontmatter_deps(text):
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    if not m:
        return set()
    for line in m.group(1).splitlines():
        if line.startswith("depends_on:"):
            return {int(x) for x in re.findall(r"\d+", line.split(":", 1)[1])}
    return set()


def dependency_text(body):
    """Lines of the dependencies section plus every 'depends on' style line."""
    lines, out, inside = body.splitlines(), [], False
    for line in lines:
        if DEP_SECTION.match(line.strip()):
            inside = True
            continue
        if inside and re.match(r"^#{1,3}\s", line):
            inside = False
        if inside:
            out.append(line)
        else:
            m = DEP_LINE.search(line)
            if m:  # only what follows the keyword: "#N" before it is not a dependency
                out.append(m.group(0))
    return out


def deps_of(repo, n, reasons):
    issue = repo.issue(n)
    found = set()
    tf = repo.task_file(n)
    found |= frontmatter_deps(tf)
    for line in dependency_text(issue["body"] or "") + dependency_text(tf):
        found |= {int(x) for x in ISSUE_REF.findall(line)}
        for k in TASK_REF.findall(line):
            epics = [l for l in issue["labels"] if l.startswith("epic:")]
            tasks = repo.epic_tasks(epics[0]) if len(epics) == 1 else []
            k = int(k)
            if 1 <= k <= len(tasks):
                found.add(tasks[k - 1])
            else:
                reasons.append(f"#{n}: cannot resolve '{line.strip()}' (Task {k}) to an issue")
    found.discard(n)
    return found


def check(repo, n):
    reasons = []
    root = repo.issue(n)
    for label in root["labels"]:
        if label.lower().startswith("blocked"):
            reasons.append(f"#{n}: label '{label}'")
    for line in (root["body"] or "").splitlines() + repo.task_file(n).splitlines():
        if HUMAN_GATE.search(line) and not re.match(r"\s*-\s*\[x\]", line, re.I):
            reasons.append(f"#{n}: human gate: {line.strip()[:160]}")
    seen, frontier = {n}, [(n, 0)]
    while frontier:
        cur, depth = frontier.pop()
        for dep in sorted(deps_of(repo, cur, reasons)):
            if dep in seen:
                continue
            seen.add(dep)
            d = repo.issue(dep)
            via = "" if cur == n else f" (via #{cur})"
            if d["state"] not in SATISFIED_STATES:
                reasons.append(f"#{dep} is {d['state']}: {d['title']}{via}")
            if depth + 1 < MAX_DEPTH:
                frontier.append((dep, depth + 1))
            else:
                reasons.append(f"#{dep}: dependency chain deeper than {MAX_DEPTH}, not checked further")
    return reasons


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("issue", type=int)
    p.add_argument("--repo")
    a = p.parse_args()
    try:
        repo = Repo(a.repo or default_repo())
        reasons = check(repo, a.issue)
    except CheckError as e:
        print(f"deps-check: {e}", file=sys.stderr)
        return 2
    if reasons:
        print(f"BLOCKED #{a.issue} ({repo.slug}):")
        for r in dict.fromkeys(reasons):
            print(f"  - {r}")
        return 3
    print(f"OK #{a.issue} ({repo.slug}): every precondition is met")
    return 0


if __name__ == "__main__":
    sys.exit(main())
