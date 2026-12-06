"""scripts/eval-fixture builds an eval fixture dir from a commit of this repo, through its CLI (owner ruling
2026-12-06): only the listed paths, the review skill at .agents/skills/spec-chat-review as it is at that commit, the
same tree on every run, and each --spool seed the review scan reads back as the seeded events."""

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "eval-fixture"
WATCH = ROOT / "skill" / "review-spec" / "scripts" / "watch-specs.sh"
SPEC = "docs/specs/mockups.spec.html"
SEED = ROOT / "tests" / "fixtures" / "eval" / "seed.jsonl"


def build(out, *args):
    return subprocess.run([str(SCRIPT), "HEAD", str(out), *args], cwd=ROOT, capture_output=True, text=True)


def tree(root):
    """Every entry under ROOT: relative path -> (kind, mode bits, bytes or link target)."""
    found = {}
    for top, dirs, files in os.walk(root):
        for name in dirs + files:
            p = os.path.join(top, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, root)
            if stat.S_ISLNK(st.st_mode):
                found[rel] = ("link", 0, os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                found[rel] = ("dir", 0, b"")
            else:
                found[rel] = ("file", st.st_mode & 0o111, Path(p).read_bytes())
    return found


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


class EvalFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def test_same_tree_on_every_run_only_listed_paths_and_the_skill_at_that_commit(self):
        args = ("--path", SPEC, "--path", "docs/specs/.viz", "--spool", f"{SPEC}={SEED}")
        one, two = self.work / "one", self.work / "two"
        for out in (one, two):
            done = build(out, *args)
            self.assertEqual(done.returncode, 0, done.stderr)
        first = tree(one)
        self.assertEqual(first, tree(two))
        self.assertEqual(sorted(p for p in first if os.sep not in p), [".agents", "docs"])
        self.assertEqual(sorted(p for p in first if p.count(os.sep) == 2 and p.startswith("docs")),
                         ["docs/specs/.viz", "docs/specs/mockups.spec.html", "docs/specs/mockups.spec.html.review"])
        self.assertNotIn("AGENTS.md", first)
        self.assertNotIn("docs/specs/threads.spec.html", first)
        self.assertEqual(Path(one, SPEC).read_bytes(), git("show", f"HEAD:{SPEC}"))
        # The skill dir holds exactly skill/review-spec's blobs at that commit, as git lists them.
        skill = {}
        for row in git("ls-tree", "-r", "-z", "HEAD", "skill/review-spec").split(b"\0"):
            if row:
                meta, path = row.split(b"\t", 1)
                mode, _, sha = meta.split()
                rel = os.path.relpath(path.decode(), "skill/review-spec")
                skill[rel] = ("link", 0, git("cat-file", "blob", sha.decode()).decode()) if mode == b"120000" else \
                    ("file", 0o111 if mode == b"100755" else 0, git("cat-file", "blob", sha.decode()))
        prefix = os.path.join(".agents", "skills", "spec-chat-review") + os.sep
        got = {p[len(prefix):]: v for p, v in first.items() if p.startswith(prefix) and v[0] != "dir"}
        self.assertEqual(got, skill)

    def test_unlisted_path_and_missing_spec_are_refused(self):
        done = build(self.work / "out", "--path", "no/such/path")
        self.assertNotEqual(done.returncode, 0)
        done = build(self.work / "out2", "--path", SPEC, "--spool", f"docs/specs/threads.spec.html={SEED}")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("threads.spec.html", done.stderr)

    def test_a_path_outside_the_fixture_is_refused_before_anything_is_written(self):
        """Owner ruling 2026-12-06 (#43): only listed fixture files are seeded; an absolute or escaping --spool spec or
        --path is refused, writing nothing, the fixture dir included."""
        outside = self.work / "scratch" / "outside.spec.html"
        outside.parent.mkdir()
        outside.write_text("<html></html>")
        out = self.work / "fixture" / "out"
        for args in (("--spool", f"{outside}={SEED}"),
                     ("--spool", f"../../scratch/outside.spec.html={SEED}"),
                     ("--path", SPEC, "--spool", f"docs/specs/../../../../scratch/outside.spec.html={SEED}"),
                     ("--path", str(ROOT / SPEC)),
                     ("--path", "../spec-chat/" + SPEC)):
            with self.subTest(args=args):
                done = build(out, *args)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("inside the fixture", done.stderr)
                self.assertEqual(sorted(p.name for p in self.work.rglob("*")), ["outside.spec.html", "scratch"])

    def test_spool_seed_is_read_back_by_the_review_scan_as_the_seeded_events(self):
        out = self.work / "out"
        done = build(out, "--path", SPEC, "--spool", f"{SPEC}={SEED}")
        self.assertEqual(done.returncode, 0, done.stderr)
        seeded = [json.loads(line) for line in SEED.read_text().splitlines() if line.strip()]
        scan = subprocess.run(["sh", str(WATCH), str(out / "docs" / "specs"), ".cursor-eval", "0", "1"],
                              capture_output=True, text=True)
        self.assertEqual(scan.returncode, 0, scan.stderr)
        rows = [line.split("\t") for line in scan.stdout.splitlines()]
        self.assertEqual({os.path.realpath(spec) for spec, _ in rows}, {os.path.realpath(out / SPEC)})
        human = out / (SPEC + ".review") / "human"
        read = [json.loads((human / name).read_text()) for _, name in rows]
        self.assertEqual(sorted(read, key=lambda e: e["id"]), sorted(seeded, key=lambda e: e["id"]))
        self.assertIn("place\t", scan.stderr)


if __name__ == "__main__":
    unittest.main()
