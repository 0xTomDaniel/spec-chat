"""Review service start on a registry: each row served, refused, or reported stale (review-service
#acceptance-stale-start, #service-stale), through the real git, counted by a git on PATH that logs and runs the real one."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "skill/review-spec/assets/review-serve.py"
REAL_GIT = shutil.which("git")


def git(repo, *args):
    subprocess.run((REAL_GIT, "-C", str(repo), *args), check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


class RegistryStartTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.registry = self.work / "registry.toml"
        shim = self.work / "bin"
        shim.mkdir()
        self.log = self.work / "git.log"
        (shim / "git").write_text('#!/bin/sh\necho "$*" >> "%s"\nexec "%s" "$@"\n' % (self.log, REAL_GIT))
        (shim / "git").chmod(0o755)
        self.env = {**os.environ, "PATH": str(shim) + os.pathsep + os.environ["PATH"]}

    def repo(self, name, specs, git_repo=True):
        repo = self.work / name
        for spec in specs:
            path = repo / spec
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"<title>{name}</title>{name} {spec}\n")
        if git_repo:
            git(repo, "init", "-b", "main")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@example.test", "add", ".")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-m", "base")
        return repo

    @staticmethod
    def row(slug, repo, spec, base="main"):
        return {
            "id": f"spec:{slug}::{spec}", "slug": slug, "root": str(repo), "narrow_root": str(repo / "docs"),
            "spec": spec, "base": base, "owner": "o", "checker": "c", "cursor_name": ".cursor-test",
        }

    def rows(self):
        """Valid rows sharing a root, a valid row of its own root, a root removed, a root that is no Git repository,
        and a spec file missing whose base resolves nowhere (a stale row's base is never checked)."""
        shared = self.repo("shared", ("docs/specs/a.spec.html", "docs/specs/b.spec.html"))
        own = self.repo("own", ("docs/specs/c.spec.html",))
        gone = self.repo("gone", ("docs/specs/d.spec.html",))
        shutil.rmtree(gone)
        plain = self.repo("plain", ("docs/specs/e.spec.html",), git_repo=False)
        return [
            self.row("sa", shared, "docs/specs/a.spec.html"),
            self.row("sb", shared, "docs/specs/b.spec.html", base="HEAD"),
            self.row("own", own, "docs/specs/c.spec.html"),
            self.row("gone", gone, "docs/specs/d.spec.html"),
            self.row("plain", plain, "docs/specs/e.spec.html"),
            self.row("lost", shared, "docs/specs/lost.spec.html", base="not-a-ref"),
        ]

    def write(self, rows):
        self.registry.write_text("".join(
            "[[resource]]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in row.items())
            for row in rows))

    def run_refused(self, rows):
        self.write(rows)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        done = subprocess.run((sys.executable, str(SERVER), "--registry", str(self.registry), "--bind", "127.0.0.1",
                               "--port", str(port)), env=self.env, capture_output=True, text=True, timeout=30)
        return done.returncode, [line.split(" ", 1)[1] for line in done.stderr.splitlines()]

    def start(self, rows):
        """Starts the service; returns its URL, the git runs up to its start line, and a stop giving its stderr."""
        self.write(rows)
        server = subprocess.Popen(
            (sys.executable, str(SERVER), "--registry", str(self.registry), "--bind", "127.0.0.1", "--port", "0"),
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop():
            if server.returncode is None:
                server.terminate()
            return server.communicate(timeout=5)[1]

        self.addCleanup(stop)
        line = server.stdout.readline()
        if "http://127.0.0.1:" not in line:
            self.fail(stop())
        runs = self.log.read_text().splitlines() if self.log.exists() else []
        return line.split(" on ", 1)[1].split()[0], runs, stop

    @staticmethod
    def status(url):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as error:
            with error:
                return error.code

    def test_each_row_is_served_or_reported_stale(self):
        rows = self.rows()
        url, _, stop = self.start(rows)
        served = {row["slug"]: self.status(f"{url}/{row['slug']}/{row['spec']}") for row in rows}
        self.assertEqual(served, {"sa": 200, "sb": 200, "own": 200, "gone": 404, "plain": 404, "lost": 404})
        warnings = [line.split(" ", 1)[1] for line in stop().splitlines() if "warning" in line]
        self.assertEqual(warnings, [
            "review-serve: warning: stale row spec:gone::docs/specs/d.spec.html: worktree is unreachable",
            "review-serve: warning: stale row spec:plain::docs/specs/e.spec.html: worktree is unreachable",
            "review-serve: warning: stale row spec:lost::docs/specs/lost.spec.html: spec file is missing",
        ])

    def test_a_bad_base_or_a_root_below_its_toplevel_refuses_the_registry(self):
        rows = self.rows()
        sa, sb, own = rows[:3]
        bad = dict(sb, base="not-a-ref")
        self.assertEqual(self.run_refused(rows[:1] + [bad] + rows[2:]),
                         (2, ["review-serve: resource base is unresolved: not-a-ref"]))
        # The first row's bad base in registry order is the one named.
        self.assertEqual(self.run_refused([sa, dict(own, base="other-bad"), bad]),
                         (2, ["review-serve: resource base is unresolved: other-bad"]))
        below = dict(own, root=str(Path(own["root"]) / "docs"), narrow_root=str(Path(own["root"]) / "docs/specs"),
                     spec="specs/c.spec.html")
        self.assertEqual(self.run_refused([sa, below]),
                         (2, ["review-serve: resource root must be the Git worktree toplevel: " + below["id"]]))

    def test_start_runs_git_once_per_distinct_root(self):
        """Three roots git can be asked about (shared, own, plain); the removed one is no directory to ask in."""
        _, runs, _ = self.start(self.rows())
        self.assertEqual(len(runs), 3, "\n".join(runs))


if __name__ == "__main__":
    unittest.main()
