# Sync — Push to GitHub & Track Progress

This phase covers pushing local epics/tasks to GitHub as issues, syncing progress as comments, and closing issues when work is done.

---

## Repository Safety Check

**Always run this before any GitHub write operation:**

```bash
remote_url=$(git remote get-url origin 2>/dev/null || echo "")
if [[ "$remote_url" == *"automazeio/ccpm"* ]]; then
  echo "❌ Cannot sync to the CCPM template repository."
  echo "Update remote: git remote set-url origin https://github.com/YOUR/REPO.git"
  exit 1
fi
REPO=$(echo "$remote_url" | sed 's|.*github.com[:/]||' | sed 's|\.git$||')
```

---

## Epic Sync — Push Epic + Tasks to GitHub

**Trigger**: User wants to push a local epic and its tasks to GitHub as issues.

### Preflight

- Verify `.claude/epics/<name>/epic.md` exists.
- Verify numbered task files exist — if none: "❌ No tasks to sync. Decompose the epic first."

### Process

Strip frontmatter with this `awk` command. Do not use `sed '1,/^---$/d; 1,/^---$/d'`: on GNU sed it deletes the whole file and the issue is created with an empty body.

```bash
strip_frontmatter() { awk 'NR==1 && $0!="---" {fm=2} fm<2 && $0=="---" {fm++; next} fm>=2' "$1"; }
```

`gh issue create` has no `--json` flag. It prints the new issue URL, so take the number from the end of it.

**Step 1 — Create epic issue:**

```bash
body_file=$(mktemp)
strip_frontmatter .claude/epics/<name>/epic.md > "$body_file"
epic_url=$(gh issue create \
  --repo "$REPO" \
  --title "Epic: <name>" \
  --body-file "$body_file" \
  --label "epic,epic:<name>,feature")
epic_number=$(echo "$epic_url" | grep -oE '[0-9]+$')
rm -f "$body_file"
```

Write `github: $epic_url` into epic.md right away (see Step 4), so an interrupted sync does not create the epic twice.

**Step 2 — Create task issues:**

Skip any task file that already has a `github:` URL — it was synced before. This makes a re-run after an interruption safe.

Link each task to the epic with the GitHub REST sub-issues API. It needs no gh extension. Do not depend on `gh sub-issue`: forks of that extension have different syntax (`inkan-tech/gh-sub-issue` takes `add <parent> --sub-issue-number <child>` and has no `--repo`), and a check on one owner name skips the link in silence. The API takes the child's numeric `id`, not its issue number.

For <5 tasks: create sequentially.
For ≥5 tasks: use parallel Task agents (3-4 tasks per batch). Each agent must use its own temp file (`mktemp`), never a shared path like `/tmp/task-body.md`.

Per task:

```bash
body_file=$(mktemp)
strip_frontmatter <task_file> > "$body_file"
task_url=$(gh issue create \
  --repo "$REPO" \
  --title "<task_name>" \
  --body-file "$body_file" \
  --label "task,epic:<name>")
task_number=$(echo "$task_url" | grep -oE '[0-9]+$')
rm -f "$body_file"

# Link the task to the epic as a sub-issue. Report a failure; do not skip it in silence.
task_id=$(gh api "repos/$REPO/issues/$task_number" --jq .id)
gh api -X POST "repos/$REPO/issues/$epic_number/sub_issues" -F sub_issue_id="$task_id" >/dev/null \
  || echo "⚠️ #$task_number not linked to epic #$epic_number"
```

Check the links after the batch: `gh api "repos/$REPO/issues/$epic_number/sub_issues" --jq '[.[].number]'`.

Right after each issue is created, write `github: $task_url` into that task file (see Step 4). Do not wait for the whole batch.

**Step 2b — Add every issue to the GitHub Project board:**

The first call creates the board `CCPM: <repo>` and links it to the repo. It stores the board in `.claude/project-board`. Later calls reuse it. New items start in `Todo`.

```bash
bash <skill_path>/references/scripts/project-board.sh ensure
bash <skill_path>/references/scripts/project-board.sh add <epic_number>
bash <skill_path>/references/scripts/project-board.sh add <task_number>   # each task
```

If a call fails (for example the `project` scope is missing: `gh auth refresh -s project`), report the error to the user and go on. The issues already exist. Re-run `add` later.

**Step 3 — Rename task files and update references:**

After all issues are created, rename `001.md` → `<issue_number>.md` and update all `depends_on`/`conflicts_with` arrays to use real issue numbers (not sequential numbers).

```bash
# Build old→new mapping, then for each task file:
sed -i.bak "s/\b001\b/<new_num_1>/g" <file>  # repeat for each mapping
mv 001.md <new_num>.md
```

**Step 4 — Update frontmatter:**

```bash
current_date=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
# Update github: and updated: fields in epic.md and each task file
github_url="https://github.com/$REPO/issues/<number>"
sed -i.bak "/^github:/c\\github: $github_url" <file>
sed -i.bak "/^updated:/c\\updated: $current_date" <file>
rm <file>.bak
```

**Step 5 — Create worktree for the epic:**

```bash
git checkout main && git pull origin main
git worktree add ../epic-<name> -b epic/<name>

# Optional Neon branch. Exits 0 when the Neon CLI or NEON_PROJECT_ID is missing.
# Stop if this exits non-zero.
bash <skill_path>/references/scripts/neon-branch.sh create <name>
```

`<skill_path>` is the directory that contains this skill's `SKILL.md`.

**Step 6 — Create github-mapping.md:**

This is a generated index, so it has no frontmatter. `validate.sh` does not check it.

```markdown
# GitHub Issue Mapping
Epic: #<N> - https://github.com/<repo>/issues/<N>
Board: https://github.com/orgs-or-users/<owner>/projects/<board_number>
Tasks:
- #<N>: <title> - https://github.com/<repo>/issues/<N>
Synced: <datetime>
```

**Output:**

```
✅ Synced epic <name> to GitHub
  Epic: #<N>
  Tasks: N sub-issues
  Worktree: ../epic-<name>
  Next: "start working on issue <N>" or "start the <name> epic"
```

---

## Full sync (`/pm sync`)

**Trigger**: `/pm sync`, "sync with GitHub", "are the epic files up to date with the issues". It compares ALL local epic and task files with ALL GitHub issues.

Epics dir: `specs/epics` if it exists, else `.claude/epics` (`--epics-dir` overrides).

### Process

1. Run the check. It reads the default branch (after a `git fetch`), writes nothing, and calls `gh` once:
   ```bash
   python3 -I <skill_path>/references/scripts/sync-check.py --repo OWNER/REPO [--ignore N ...]
   ```
   Add `--json` for machine output, `--closed-word WORD` for an extra "closed" status word. Use `--ignore N` for known intentional gaps (katamental: `--ignore 579`, a monthly recurring check). Exit 0: nothing to do. Exit 1: gaps. Exit 2: error.
2. Read the report:
   - (a) local open, GitHub closed: the script fixes it (`status:` and `updated:` only).
   - (c) open GitHub issue without a local file: the script creates the file (epic with `epic` + `epic:<name>` labels: `<epics>/<name>/epic.md`; task with `epic:<name>`: `<epics>/<name>/<N>.md`; no epic label: `<epics>/hors-epic/<N>.md`, option `--orphan-epic`).
   - (b) local closed, GitHub open; (d) local file whose issue does not exist; (e) epic issue open while all its task issues are closed: report these to the user as decisions. Never fix them yourself.
3. If (a) or (c) is not empty, apply in a NEW worktree branched from the default branch. Never apply in the main checkout:
   ```bash
   git fetch origin && git coworktree add -b chore/pm-sync-<date> <path> origin/<default>
   python3 -I <skill_path>/references/scripts/sync-check.py --repo OWNER/REPO --worktree --root <path> --apply
   ```
   `--apply` works only with `--worktree`. Check `git diff`: the PR changes only the epics dir.
4. Commit signed (project rules), push, open a PR. Add a PR comment saying it resolves no issue (a sync closes none). Merge only as the project rules say.
5. Run step 1 again after the merge: it must exit 0 (or list only the decisions of (b), (d), (e)).

### Rules

- Never close or reopen a GitHub issue from a sync. The local files follow GitHub, not the reverse.
- Never close an epic issue without asking the user, even when (e) lists it.
- Report (b), (d) and (e) in the final answer as questions for the user.

---

## Issue Sync — Post Progress to GitHub

**Trigger**: User wants to sync local development progress to a GitHub issue as a comment.

### Preflight

- Verify issue exists: `gh issue view <N> --json state`
- Check `.claude/epics/*/updates/<N>/` exists with a `progress.md` file.
- Check `last_sync` in progress.md — if synced <5 minutes ago, confirm before proceeding.

### Process

Gather updates from `.claude/epics/<epic>/updates/<N>/` (progress.md, notes.md, commits.md).

Format and post a comment:

```bash
gh issue comment <N> --body-file /tmp/update-comment.md
```

Comment format:

```markdown
## 🔄 Progress Update - <date>

### ✅ Completed Work
### 🔄 In Progress
### 📝 Technical Notes
### 📊 Acceptance Criteria Status
### 🚀 Next Steps
### ⚠️ Blockers

---
*Progress: N% | Synced at <timestamp>*
```

After posting: update `last_sync` in progress.md frontmatter, update `updated` in the task file.

Add sync marker to local files to prevent duplicate comments:

```markdown
<!-- SYNCED: <datetime> -->
```

---

## Closing an Issue

**Trigger**: User marks a task complete.

### Process

1. Find the local task file (`.claude/epics/*/<N>.md`).
2. Update frontmatter: `status: closed`, `updated: <now>`.
3. Post completion comment:

```bash
echo "✅ Task completed — all acceptance criteria met." | gh issue comment <N> --body-file -
gh issue close <N>
bash <skill_path>/references/scripts/project-board.sh status <N> Done
```

4. Check off the task in the epic issue body:

```bash
gh issue view <epic_N> --json body -q .body > /tmp/epic-body.md
sed -i "s/- \[ \] #<N>/- [x] #<N>/" /tmp/epic-body.md
gh issue edit <epic_N> --body-file /tmp/epic-body.md
```

5. Recalculate and update epic progress: `progress = closed_tasks / total_tasks * 100`
6. If this issue had its own Neon branch, delete just that child. No-op when Neon is not configured:

```bash
bash <skill_path>/references/scripts/neon-branch.sh cleanup <epic_name> --issue <N>
```

---

## Merging an Epic

**Trigger**: User wants to merge a completed epic back to main.

### Preflight

- Verify worktree `../epic-<name>` exists.
- Check for uncommitted changes in the worktree — block if dirty.
- Warn if any task issues are still open.

### Process

```bash
# From worktree: run project tests if detectable
cd ../epic-<name>
# detect and run: npm test / pytest / cargo test / go test / etc.

# From main repo:
git checkout main && git pull origin main
git merge epic/<name> --no-ff -m "Merge epic: <name>"
git push origin main

# Delete Neon branches for this epic (children first). No-op when Neon is not configured.
# Stop if this exits non-zero.
bash <skill_path>/references/scripts/neon-branch.sh cleanup <name>

# Cleanup
git worktree remove ../epic-<name>
git branch -d epic/<name>
git push origin --delete epic/<name>

# Archive
mkdir -p .claude/epics/archived/
mv .claude/epics/<name> .claude/epics/archived/

# Close GitHub issues
epic_issue=$(grep 'github:' .claude/epics/archived/<name>/epic.md | grep -oE '[0-9]+$')
gh issue close $epic_issue -c "Epic completed and merged to main"
bash <skill_path>/references/scripts/project-board.sh status $epic_issue Done
```

Update epic.md frontmatter: `status: completed`.

---

## Reporting a Bug Against a Completed Issue

**Trigger**: User finds a bug while testing a completed or in-progress issue — e.g. "found a bug in issue 42", "email validation is broken, came up while testing issue 42".

The workflow should stay automated: create a linked bug task without losing context from the original issue.

### Process

**Step 1 — Read the original issue for context:**

```bash
gh issue view <original_N> --json title,body,labels
```

Also read the local task file if it exists: `.claude/epics/*/<original_N>.md`

**Step 2 — Create a local bug task file:**

```markdown
---
name: Bug: <short description>
status: open
created: <run: date -u +"%Y-%m-%dT%H:%M:%SZ">
updated: <same>
github: (will be set on sync)
depends_on: []
parallel: false
conflicts_with: []
bug_for: <original_N>
---

# Bug: <short description>

## Context
Found while working on / testing issue #<original_N>: <original title>

## Description
<what's broken>

## Steps to Reproduce
<steps>

## Expected vs Actual
- Expected: 
- Actual: 

## Acceptance Criteria
- [ ] Bug is fixed
- [ ] Original issue #<original_N> behaviour is unaffected

## Effort Estimate
- Size: XS/S
```

Save to `.claude/epics/<same_epic_as_original>/bug-<original_N>-<slug>.md`

**Step 3 — Create a linked GitHub issue:**

```bash
bug_url=$(gh issue create \
  --repo "$REPO" \
  --title "Bug: <short description>" \
  --body-file "$body_file" \
  --label "bug,epic:<epic_name>")
bug_number=$(echo "$bug_url" | grep -oE '[0-9]+$')
```

`$body_file` is the bug task body without frontmatter (use `strip_frontmatter` and `mktemp` as in Epic Sync).

The issue body should open with `Fixes / follow-up to #<original_N>` so GitHub auto-links them.

**Step 4 — Update the local file** with the GitHub issue number and rename to `<new_N>.md`.

**Output:**

```
✅ Bug issue created: #<new_N> — "Bug: <short description>"
  Linked to: #<original_N>
  Epic: <epic_name>

Start fixing it: "start working on issue <new_N>"
```

Add the bug issue to the board: `bash <skill_path>/references/scripts/project-board.sh add <new_N>`.
