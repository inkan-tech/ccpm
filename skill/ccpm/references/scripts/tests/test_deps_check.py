import importlib.util
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("deps_check", os.path.join(HERE, "..", "deps-check.py"))
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)


def fake_gh(issues, tree=()):
    def gh(*args):
        if args[:2] == ("issue", "view"):
            i = issues[int(args[2])]
            return json.dumps({"number": int(args[2]), "state": i["state"], "title": i.get("title", "t"),
                               "body": i.get("body", ""), "labels": [{"name": l} for l in i.get("labels", [])]})
        if args[:2] == ("repo", "view"):
            return "main"
        if args[0] == "api" and "git/trees" in args[1]:
            return json.dumps({"tree": []})
        raise AssertionError(args)
    return gh


class TestDeps(unittest.TestCase):
    def check(self, issues, n):
        dc.gh = fake_gh(issues)
        return dc.check(dc.Repo("o/r"), n)

    def test_merged_dependency_is_satisfied(self):
        issues = {1: {"state": "OPEN", "body": "Depends on #917"}, 917: {"state": "MERGED"}}
        self.assertEqual(self.check(issues, 1), [])

    def test_open_dependency_blocks(self):
        issues = {1: {"state": "OPEN", "body": "Depends on #2"}, 2: {"state": "OPEN", "title": "dep"}}
        self.assertEqual(self.check(issues, 1), ["#2 is OPEN: dep"])

    def test_closed_dependency_ok(self):
        issues = {1: {"state": "OPEN", "body": "Blocked by #2"}, 2: {"state": "CLOSED"}}
        self.assertEqual(self.check(issues, 1), [])

    def test_attendus_is_not_a_keyword(self):
        issues = {1: {"state": "OPEN", "body": "Les attendus du programme, voir #2"}, 2: {"state": "OPEN"}}
        self.assertEqual(self.check(issues, 1), [])

    def test_attend_is_a_keyword(self):
        issues = {1: {"state": "OPEN", "body": "Attend #2"}, 2: {"state": "OPEN"}}
        self.assertEqual(len(self.check(issues, 1)), 1)

    def test_only_refs_after_keyword(self):
        body = "Suite de #3, fait après #2 de la série"
        issues = {1: {"state": "OPEN", "body": body}, 2: {"state": "CLOSED"}, 3: {"state": "OPEN"}}
        self.assertEqual(self.check(issues, 1), [])

    def test_after_inside_word_ignored(self):
        self.assertEqual(dc.dependency_text("thereafter #4"), [])

    def test_dependencies_section_keeps_whole_lines(self):
        body = "## Dependencies\n- #5 and #6\n\n## Other\n- #7"
        issues = {1: {"state": "OPEN", "body": body}, 5: {"state": "OPEN"}, 6: {"state": "OPEN"}, 7: {"state": "OPEN"}}
        self.assertEqual(len(self.check(issues, 1)), 2)


if __name__ == "__main__":
    unittest.main()
