import importlib.util
import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("sync_check", os.path.join(HERE, "..", "sync-check.py"))
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


def fm(status, n, extra=""):
    return f"---\nname: t{n}\nstatus: {status}\nupdated: 2026-01-01T00:00:00Z\n{extra}github: https://github.com/o/r/issues/{n}\n---\n\nbody\n"


def issue(n, state="OPEN", labels=(), title=None, body="", reason=""):
    return {"number": n, "state": state, "stateReason": reason, "title": title or f"Issue {n}",
            "labels": [{"name": l} for l in labels], "body": body,
            "createdAt": "2026-02-02T00:00:00Z", "updatedAt": "2026-02-03T00:00:00Z"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as f:
            return f.read()

    def run_main(self, issues, *args):
        jp = os.path.join(self.root, "issues.json")
        with open(jp, "w") as f:
            json.dump(issues, f)
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sc.main(["--root", self.root, "--worktree", "--issues-json", jp,
                            "--repo", "o/r", "--json", *args])
        return code, json.loads(buf.getvalue())


class TestClassify(Base):
    def setUp(self):
        super().setUp()
        d = "specs/epics/e1"
        self.write(f"{d}/epic.md", fm("open", 1))
        self.write(f"{d}/2.md", fm("open", 2))      # a: GH closed
        self.write(f"{d}/3.md", fm("livrée", 3))    # b: GH open
        self.write(f"{d}/4.md", fm("done", 4))      # ok
        self.write(f"{d}/5.md", fm("open", 5))      # d: no issue
        self.write(f"{d}/6.md", fm("weird", 6))     # open vocabulary, GH open: ok
        self.write(f"{d}/github-mapping.md", fm("open", 99))
        self.write(f"{d}/2-analysis.md", fm("open", 98))
        self.write(f"{d}/updates/7.md", fm("open", 97))
        self.write("specs/epics/archived/x.md", fm("open", 96))
        self.issues = [
            issue(1, labels=["epic", "epic:e1"]), issue(2, "CLOSED", ["task", "epic:e1"], reason="COMPLETED"),
            issue(3, labels=["task", "epic:e1"]), issue(4, "CLOSED", ["task", "epic:e1"]),
            issue(6, labels=["task", "epic:e1"]),
            issue(8, labels=["bug"]), issue(579, labels=["recurring"]),
        ]

    def test_classification(self):
        code, out = self.run_main(self.issues, "--ignore", "579")
        r = out["report"]
        self.assertEqual(code, 1)
        self.assertEqual([x["number"] for x in r["a"]], [2])
        self.assertEqual(r["a"][0]["state_reason"], "COMPLETED")
        self.assertEqual([x["number"] for x in r["b"]], [3])
        self.assertEqual([x["number"] for x in r["c"]], [8])
        self.assertEqual([x["number"] for x in r["d"]], [5])
        self.assertEqual(r["e"], [])
        self.assertEqual(out["epics_dir"], "specs/epics")

    def test_ignore_list(self):
        _, out = self.run_main(self.issues, "--ignore", "579", "--ignore", "8", "--ignore", "2")
        self.assertEqual(out["report"]["c"], [])
        self.assertEqual(out["report"]["a"], [])
        _, out = self.run_main(self.issues)
        self.assertEqual([x["number"] for x in out["report"]["c"]], [8, 579])

    def test_status_with_suffix_is_closed(self):
        self.assertTrue(sc.is_closed("livrée (déployée le 2026-11-05)", sc.DEFAULT_CLOSED))
        self.assertFalse(sc.is_closed("in-progress", sc.DEFAULT_CLOSED))
        self.assertFalse(sc.is_closed("", sc.DEFAULT_CLOSED))

    def test_closed_word(self):
        _, out = self.run_main(self.issues, "--ignore", "579", "--closed-word", "weird")
        self.assertIn(6, [x["number"] for x in out["report"]["b"]])

    def test_epic_all_tasks_closed(self):
        issues = [issue(1, labels=["epic", "epic:e1"]), issue(2, "CLOSED", ["task", "epic:e1"]),
                  issue(4, "CLOSED", ["task", "epic:e1"])]
        _, out = self.run_main(issues)
        self.assertEqual(out["report"]["e"], [{"number": 1, "epic": "e1", "tasks": 2}])

    def test_fallback_claude_epics(self):
        self.tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp2.cleanup)
        os.makedirs(os.path.join(self.tmp2.name, ".claude/epics/x"))
        src = sc.Source(self.tmp2.name)
        self.assertEqual(sc.find_epics_dir(src, None), ".claude/epics")

    def test_apply_refused_without_worktree(self):
        self.assertEqual(sc.main(["--root", self.root, "--apply", "--ref", "HEAD"]), 2)


class TestApply(Base):
    def test_nothing_to_do(self):
        self.write("specs/epics/e2/10.md", fm("closed", 10))
        code, out = self.run_main([issue(10, "CLOSED")], "--epics-dir", "specs/epics")
        self.assertEqual(code, 0)

    def test_apply_status_and_updated(self):
        self.write("specs/epics/e1/epic.md", fm("open", 1))
        self.write("specs/epics/e1/2.md", fm("open", 2, "blocked: [x]\n"))
        issues = [issue(1, "CLOSED"), issue(2, "CLOSED")]
        code, out = self.run_main(issues, "--apply")
        self.assertEqual(code, 0)
        epic, task = self.read("specs/epics/e1/epic.md"), self.read("specs/epics/e1/2.md")
        self.assertIn("\nstatus: completed\n", epic)
        self.assertIn("\nstatus: closed\n", task)
        self.assertNotIn("updated: 2026-01-01", task)
        self.assertIn("\nblocked: [x]\n", task)
        self.assertIn("\nname: t2\n", task)
        self.assertIn("github: https://github.com/o/r/issues/2\n---\n\nbody\n", task)

    def test_set_frontmatter_adds_own_line(self):
        t = "---\nname: a\nstatus: open\n---\nbody"
        r = sc.set_frontmatter(t, "updated", "X")
        self.assertEqual(r, "---\nname: a\nstatus: open\nupdated: X\n---\nbody")
        self.assertEqual(sc.set_frontmatter("no fm", "a", "b"), "no fm")

    def test_create_orphan_files(self):
        self.write("specs/epics/e0/1.md", fm("closed", 1))
        issues = [
            issue(1, "CLOSED"),
            issue(10, labels=["epic", "epic:neo"], title='Epic: "neo"', body="Epic body"),
            issue(11, labels=["task", "epic:neo", "blocked-founder"], title="Task 11", body="Task body"),
            issue(12, labels=["bug"], title="Loose bug", body="Bug body"),
        ]
        code, out = self.run_main(issues, "--apply")
        self.assertEqual(code, 0)
        epic = self.read("specs/epics/neo/epic.md")
        self.assertIn('name: "Epic: \\"neo\\""', epic)
        self.assertIn("\nstatus: open\n", epic)
        self.assertIn("\nepic: neo\n", epic)
        self.assertIn("\ngithub: https://github.com/o/r/issues/10\n", epic)
        self.assertTrue(epic.rstrip().endswith("# Epic: \"neo\"\n\nEpic body".rstrip()))
        task = self.read("specs/epics/neo/11.md")
        self.assertIn("\ndepends_on: []\nblocked: [blocked-founder]\nsource: fichier créé depuis l'issue GitHub (pm sync,", task)
        self.assertTrue(os.path.exists(os.path.join(self.root, "specs/epics/hors-epic/12.md")))
        # second run: nothing left to do
        code, _ = self.run_main(issues)
        self.assertEqual(code, 0)

    def test_orphan_epic_option_and_no_overwrite(self):
        self.write("specs/epics/e0/1.md", fm("closed", 1))
        self.write("specs/epics/neo/11.md", "existing\n")  # no github url, so not local
        issues = [issue(1, "CLOSED"), issue(11, labels=["epic:neo"]), issue(12, labels=["bug"])]
        code, out = self.run_main(issues, "--apply", "--orphan-epic", "divers")
        self.assertEqual(code, 1)
        self.assertEqual(self.read("specs/epics/neo/11.md"), "existing\n")
        self.assertTrue(os.path.exists(os.path.join(self.root, "specs/epics/divers/12.md")))
        self.assertEqual(len(out["applied"]["skipped"]), 1)


class TestGitRef(Base):
    def test_read_from_ref(self):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@t")
        self.write("specs/epics/e1/2.md", fm("open", 2))
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
            subprocess.run(["git", *cmd], cwd=self.root, check=True, env=env)
        os.remove(os.path.join(self.root, "specs/epics/e1/2.md"))  # working tree differs from ref
        jp = os.path.join(self.root, "i.json")
        with open(jp, "w") as f:
            json.dump([issue(2, "CLOSED")], f)
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sc.main(["--root", self.root, "--ref", "HEAD", "--issues-json", jp, "--json"])
        self.assertEqual(code, 1)
        self.assertEqual([x["number"] for x in json.loads(buf.getvalue())["report"]["a"]], [2])


if __name__ == "__main__":
    unittest.main()
