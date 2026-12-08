"""scripts/run-tests as the seam of a test's criteria and its two hooks (its header; AGENTS.md Commands, Tag a test):
every tag names an acceptance criterion of its spec, `--criteria` reads headers and runs no test, and each hook does
what the header says while the run without them stays as it was."""

import json
import os
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = "Criterion: "


def run_tests(*args, **hooks):
    """scripts/run-tests from the repo root with only the hooks given: none of the caller's own (a run that captures
    this one sets them), nor its CI annotations."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("SPEC_CHAT_TEST_PREFIX", "SPEC_CHAT_TEST_RESULTS", "GITHUB_ACTIONS")}
    env.update(hooks)
    return subprocess.run(["sh", "scripts/run-tests", *args], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)


def criteria(spec):
    """The data-anchor of each data-acceptance-criterion element of docs/specs/<spec>.spec.html; none for no such spec."""
    path = ROOT / "docs/specs" / f"{spec}.spec.html"
    found = set()

    class Parser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "data-acceptance-criterion" in attrs and attrs.get("data-anchor"):
                found.add(attrs["data-anchor"])

    if path.is_file():
        Parser().feed(path.read_text(encoding="utf-8"))
    return found


class RunTestsCriteria(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))

    def tearDown(self):
        for path in sorted(self.dir.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        self.dir.rmdir()

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return str(path)

    def test_every_tag_names_an_acceptance_criterion_of_its_spec(self):
        """Every test's tag names the data-anchor of a data-acceptance-criterion element of docs/specs/<spec>.spec.html."""
        run = run_tests("--criteria")
        self.assertEqual(run.returncode, 0, run.stderr)
        tags = json.loads(run.stdout)
        for test, ids in tags.items():
            for id in ids:
                spec, _, anchor = id.partition("#")
                self.assertTrue(anchor in criteria(spec), f"{test}: {TAG}{id} names no acceptance criterion")
        self.assertEqual(tags["tests/review-serve-multi.py"], ["review-index#acceptance-index-tokens"])

    def test_criteria_reads_each_file_header_in_its_comment_syntax_and_runs_no_test(self):
        ran = self.dir / "ran"
        sh = self.write("a.sh", f"#!/bin/sh\n# {TAG}s#acceptance-one\n#\n# {TAG}s#acceptance-two\ntouch '{ran}'\n")
        py = self.write("b.py", f"# {TAG}s#acceptance-three\n'''Doc.'''\n# {TAG}s#not-header\nopen('{ran}', 'w')\n")
        mjs = self.write("c.mjs", f"// {TAG}s#acceptance-four\n# {TAG}s#wrong-syntax\n")
        none = self.write("d.sh", f"echo\n# {TAG}s#not-header\n")
        run = run_tests("--criteria", sh, py, mjs, none)
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertEqual(json.loads(run.stdout), {sh: ["s#acceptance-one", "s#acceptance-two"],
                                                  py: ["s#acceptance-three"], mjs: ["s#acceptance-four"]})
        self.assertFalse(ran.exists(), "--criteria ran a test")

    def test_without_hooks_the_run_prints_and_exits_as_before(self):
        good = self.write("good.sh", "echo said-good\n")
        bad = self.write("bad.sh", "exit 3\n")
        run = run_tests(good)
        self.assertEqual((run.returncode, run.stdout), (0, f"said-good\nok {good}\n"))
        run = run_tests(good, bad)
        self.assertEqual((run.returncode, run.stdout), (1, f"said-good\nok {good}\nFAIL {bad}\n"))

    def test_results_get_one_line_per_file_run_with_its_outcome(self):
        good = self.write('q"uote.sh', "true\n")
        bad = self.write("bad.sh", "exit 3\n")
        # A server it starts names the run directory (TMPDIR) on its command line, as a test's servers do.
        left = self.write("left.sh", "python3 -c 'import time; time.sleep(60)' \"$TMPDIR\" &\n")
        results = self.dir / "r.jsonl"
        results.write_text('{"case": "earlier"}\n')
        run = run_tests(good, bad, left, SPEC_CHAT_TEST_RESULTS=str(results))
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, f"ok {good}\nFAIL {bad}\nok {left}\nFAIL {left} left processes running\n")
        lines = [json.loads(line) for line in results.read_text().splitlines()]
        self.assertEqual(lines[0], {"case": "earlier"})
        self.assertEqual([(line["case"], line["outcome"]) for line in lines[1:]],
                         [(good, "passed"), (bad, "failed"), (left, "error")])
        for line in lines[1:]:
            self.assertIsInstance(line["seconds"], int)
        self.assertNotIn("why", lines[1])
        self.assertEqual(lines[2]["why"], "exit 3")
        self.assertIn("time.sleep(60)", lines[3]["why"])

    def test_the_prefix_goes_before_each_command_with_the_file_as_one_argument(self):
        log = self.dir / "log"
        wrap = self.write("wrap.sh", f'echo "$#:$1" >> \'{log}\'; shift; exec "$@"\n')
        one = self.write("one.py", "print('said-one')\n")
        two = self.write("two.mjs", "process.exit(2)\n")
        run = run_tests(one, two, SPEC_CHAT_TEST_PREFIX=f"sh {wrap}")
        self.assertEqual((run.returncode, run.stdout), (1, f"said-one\nok {one}\nFAIL {two}\n"))
        self.assertEqual(log.read_text(), f"3:{one}\n3:{two}\n")
        run = run_tests(one, SPEC_CHAT_TEST_PREFIX="")
        self.assertEqual((run.returncode, run.stdout), (0, f"said-one\nok {one}\n"))


if __name__ == "__main__":
    unittest.main()
