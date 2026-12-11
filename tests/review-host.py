import contextlib
import email.utils
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_PATH = ROOT / "skill/review-spec/scripts/review-host.py"
FAKE_SYSTEMD = ROOT / "tests/fixtures/fake-systemd"
UNIT = "spec-chat-review.service"
SERVER_PATH = ROOT / "skill/review-spec/assets/review-serve.py"

_spec = importlib.util.spec_from_file_location("review_host", LAUNCHER_PATH)
review_host = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(review_host)


_wake_spec = importlib.util.spec_from_file_location("review_host_wake", ROOT / "tests/review-host-wake.py")
review_host_wake = importlib.util.module_from_spec(_wake_spec)
assert _wake_spec.loader is not None
_wake_spec.loader.exec_module(review_host_wake)
FakeWaker = review_host_wake.FakeWaker


def outbound_address():
    """A concrete non-loopback address of this machine, for public-bind proofs; skip without one."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 80))
            address = probe.getsockname()[0]
        except OSError:
            address = ""
    if not address or address.startswith("127."):
        raise unittest.SkipTest("no non-loopback address for a public bind")
    return address


def stop_processes_naming(directory):
    """End every process whose command line names this test's directory: the servers register detached into their
    own session, so a test owns them only through the paths it gave them. Reads `ps`, not /proc, so the sweep also
    works where the launcher cannot recognise its own server (no /proc), and on failure or interrupt."""
    names = {str(directory), str(Path(directory).resolve())}
    listing = subprocess.run(["ps", "-ax", "-ww", "-o", "pid=,command="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, check=False).stdout
    pids = [int(pid) for pid, _, command in (line.strip().partition(" ") for line in listing.splitlines())
            if pid.isdigit() and int(pid) != os.getpid() and any(name in command for name in names)]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            with contextlib.suppress(OSError):
                os.kill(pid, sig)
        deadline = time.monotonic() + 3
        while pids and time.monotonic() < deadline:
            pids = [pid for pid in pids if alive(pid)]
            time.sleep(0.05)


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def request(url, *, method="GET", body=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, method=method), timeout=4) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class ReviewHostTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="spec-chat-review-host-")
        self.work = Path(self.temp.name)
        # Registered first, so it runs last: after the test's own cleanups, even when the test fails.
        self.addCleanup(stop_processes_naming, self.work)
        self.repo = self.work / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "tests@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Spec Chat tests"], check=True)
        self.spec = self.repo / "docs/specs/review.spec.html"
        self.second_spec = self.repo / "docs/specs/second.spec.html"
        self.spec.parent.mkdir(parents=True)
        self.spec.write_text("<!doctype html><title>review</title><p>current</p>\n", encoding="utf-8")
        self.second_spec.write_text("<!doctype html><title>second</title><p>current</p>\n", encoding="utf-8")
        self.review = Path(str(self.spec) + ".review")
        (self.review / "human").mkdir(parents=True)
        (self.review / "agent").mkdir()
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "seed"], check=True)
        self.base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
        ).strip()
        self.states = []
        # Every test runs in the default Herdr session of its own state home; a test names any other session itself.
        environ = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.work / "xdg")})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("HERDR_SESSION", None)

    def tearDown(self):
        for state in self.states:
            registry = Path(state) / "registry.toml"
            try:
                document = tomllib.loads(registry.read_text(encoding="utf-8"))
                process = document.get("process", {})
                pid = process.get("pid")
                if review_host.process_owns_registry(pid, registry):
                    review_host.stop_process(pid, registry)
            except (FileNotFoundError, OSError, ValueError, review_host.LauncherError):
                pass
        self.temp.cleanup()

    def port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def resource(self, project="review", spec="review"):
        return f"{project}={self.repo}:docs/specs/{spec}.spec.html@{self.base}"

    def run_cli(self, *args, state=None, ports=None, env=None):
        state = Path(state or self.work / "state")
        if state not in self.states:
            self.states.append(state)
        env = {**os.environ, **(env or {})}
        env["SPEC_CHAT_APPROVED_INGRESS_PORTS"] = str(ports or self.port())
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            ["python3", str(LAUNCHER_PATH), *args],
            cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
        )

    def register_args(self, state, project="review", slug="ann45", spec="review", **extra):
        args = [
            "register", "--state-dir", str(state), "--resource", self.resource(project, spec),
            "--owner", "owner", "--checker", "checker", "--cursor-name", ".cursor-test",
            "--slug", slug,
        ]
        for key, value in extra.items():
            args.extend([f"--{key.replace('_', '-')}", value])
        return args

    def registry(self, state):
        with (Path(state) / "registry.toml").open("rb") as stream:
            return tomllib.load(stream)

    def test_register_remove_stop_and_registry_shape(self):
        """review-service #acceptance-standalone: a first spec starts a private loopback service and reports its
        tunnel. compared-range #acceptance-compat: registration proves the served spec and baseline, then succeeds."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        document = self.registry(state)
        self.assertEqual(document["process"]["bind"], "127.0.0.1")
        self.assertEqual(set(document["process"]), {"pid", "port", "bind", "host", "commit", "url"})
        # review-service #published-process: the commit its clone's code was at as the service started.
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, capture_output=True, check=True)
        self.assertEqual(document["process"]["commit"], head.stdout.strip())
        self.assertIn(f"ssh -L {document['process']['port']}:127.0.0.1:", started.stdout)
        self.assertEqual(len(document["resource"]), 1)
        resource = document["resource"][0]
        self.assertEqual(resource["slug"], "ann45")
        for field in ("lifecycle", "cursor_snapshot", "finish_event"):
            self.assertNotIn(field, resource)
        url = next(line.split("review URL: ", 1)[1] for line in started.stdout.splitlines() if line.startswith("review URL: "))
        status, body = request(url + "/ann45/docs/specs/review.spec.html")
        self.assertEqual((status, body), (200, self.spec.read_bytes()))

        rid = resource["id"]
        removed = self.run_cli("remove", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.registry(state).get("resource", []), [])
        self.assertEqual(self.registry(state)["process"], document["process"])
        self.assertEqual(request(url + "/ann45/docs/specs/review.spec.html")[0], 404)

        stopped = self.run_cli("stop", "--state-dir", str(state), state=state)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertFalse(review_host.process_owns_registry(document["process"]["pid"], Path(state) / "registry.toml"))

    def test_register_records_a_ref_base_as_its_resolved_commit(self):
        """compared-range #reviewed-default: a branch base never moves the row."""
        state = self.work / "state"
        args = self.register_args(state)
        args[args.index("--resource") + 1] = f"review={self.repo}:docs/specs/review.spec.html@main"
        started = self.run_cli(*args, state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.registry(state)["resource"][0]["base"], self.base)

    def test_register_proves_a_spec_whose_served_page_gains_share_meta(self):
        """review-service #acceptance-share-meta-register: a spec with a real head and no description or Open Graph
        meta registers and reports its link; the proof compares the served page with the file plus the meta the
        service adds (#published-spec-page, review-preflight #compatibility-http-proof). #acceptance-share-meta:
        the page carries that meta and the file is unchanged."""
        source = (b'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>Project rules</title>\n'
                  b'</head>\n<body><p data-anchor="rule">rules</p></body>\n</html>\n')
        self.spec.write_bytes(source)
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        link = f"{self.url(started)}/ann45/docs/specs/review.spec.html"
        self.assertIn(f"URL: {link} ", started.stdout)
        self.assertEqual(len(self.registry(state)["resource"]), 1)
        status, body = request(link)
        self.assertEqual(status, 200)
        for meta in ('<meta name="description" content="Project rules">', '<meta property="og:type" content="article">',
                     '<meta property="og:title" content="Project rules">',
                     '<meta property="og:description" content="Project rules">'):
            self.assertIn(meta.encode(), body.split(b"</head>", 1)[0])
        self.assertEqual(self.spec.read_bytes(), source)

    def wake_lines(self, result):
        return [line.split(" URL: ", 1)[1].split(" ", 1)[1] for line in result.stdout.splitlines()
                if " URL: " in line and not line.startswith("review URL: ")]

    def test_register_prints_wake_verified_only_when_the_wake_provider_resolves_owner(self):
        """host-wake #acceptance-register-report, #acceptance-register-unverified; review-service #acceptance-wake
        (registration half; review-host-wake.py proves the wake)."""
        state = self.work / "state"
        waker = FakeWaker(self.work, state)
        waker.agent("owner")
        verified = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(self.wake_lines(verified), ["wake=verified owner=owner"])
        waker.agent("owner", False)
        unresolved = self.run_cli(*self.register_args(state, spec="second"), state=state)
        self.assertEqual(unresolved.returncode, 0, unresolved.stderr)
        self.assertEqual(self.wake_lines(unresolved), ["wake=unavailable owner=owner"])
        self.assertEqual(waker.says(), [], "registration never prompts the owner")

    def test_register_without_wake_provider_prints_wake_unavailable(self):
        """review-service #acceptance-standalone-no-providers-wake; host-wake #acceptance-no-provider-report
        (review-host-wake.py proves the hand-off)."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.wake_lines(started), ["wake=unavailable owner=owner"])

    def test_scope_row_registers_with_no_spec_and_reports_wake_verified(self):
        """comment-layer #acceptance-scope-row; review-service #lane-command, #published-table: a scope row holds no
        project, path, spec, root, narrow_root, or base, and serves no page."""
        state = self.work / "state"
        waker = FakeWaker(self.work, state)
        waker.agent("w1:pOps")
        started = self.run_cli("register", "--state-dir", str(state), "--slug", "operator-desk", "--owner", "w1:pOps",
                               state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn("scope:operator-desk scope operator-desk wake=verified owner=w1:pOps", started.stdout)
        rows = self.registry(state)["resource"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), {"id", "slug", "owner", "checker", "cursor_name", "registered_at", "updated_at"})
        self.assertEqual((rows[0]["checker"], rows[0]["cursor_name"]), ("w1:pOps", ".cursor-owner"))
        self.assertEqual(waker.says(), [], "registration never prompts the owner")
        # A lane's spec joins beside it at its plain path; reviewed has no spec to act on for a scope row.
        lane = self.run_cli(*self.register_args(state, slug="operator-desk"), state=state)
        self.assertEqual(lane.returncode, 0, lane.stderr)
        self.assertIn(f"{self.url(lane)}/operator-desk/docs/specs/review.spec.html ", lane.stdout)
        refused = self.run_cli("reviewed", "--state-dir", str(state), "--id", "scope:operator-desk", state=state)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("scope row", refused.stderr)
        status, body = request(self.url(lane) + "/")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b"review.spec.html"), 1)

    def test_scope_row_needs_one_slug_and_owner(self):
        state = self.work / "state"
        for args in (("--owner", "w1:p1"), ("--slug", "a", "--slug", "b", "--owner", "w1:p1"),
                     ("--slug", "a", "--owner", "w1:p1", "--base", "main"), ("--slug", "static", "--owner", "w1:p1")):
            refused = self.run_cli("register", "--state-dir", str(state), *args, state=state)
            self.assertEqual(refused.returncode, 1, args)
        self.assertFalse((state / "registry.toml").exists())

    def test_removing_a_scopes_last_row_deletes_its_hosted_threads(self):
        """comment-layer #acceptance-teardown; review-service #store-hosted: remove deletes them with the scope's
        last row, and only then."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        scope_row = self.run_cli("register", "--state-dir", str(state), "--slug", "ann45", "--owner", "w1:pOps",
                                 state=state)
        self.assertEqual(scope_row.returncode, 0, scope_row.stderr)
        hosted = state / "comments" / "ann45"
        (hosted / "human").mkdir(parents=True)
        (hosted / "human" / "100-comment-c1.json").write_text("{}")
        other = state / "comments" / "other"
        (other / "human").mkdir(parents=True)
        spec_id = next(row["id"] for row in self.registry(state)["resource"] if "spec" in row)
        removed = self.run_cli("remove", "--state-dir", str(state), "--id", spec_id, state=state)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertTrue((hosted / "human" / "100-comment-c1.json").exists(), "the scope row still holds the scope")
        removed = self.run_cli("remove", "--state-dir", str(state), "--id", "scope:ann45", state=state)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(hosted.exists())
        self.assertTrue(other.exists(), "another scope's threads stay")
        self.assertEqual(self.registry(state).get("resource", []), [])

    def test_register_adds_to_existing_server(self):
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        process = self.registry(state)["process"]
        second = self.run_cli(
            *self.register_args(state, project="second", slug="ann45", spec="second"), state=state, ports=process["port"]
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self.registry(state)["resource"]), 2)

    def test_different_slugs_can_register_and_serve_the_same_spec(self):
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state, slug="lane-one"), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli(*self.register_args(state, slug="lane-two"), state=state)
        self.assertEqual(second.returncode, 0, second.stderr)

        resources = self.registry(state)["resource"]
        self.assertEqual({resource["id"] for resource in resources}, {
            "spec:lane-one:review::docs/specs/review.spec.html",
            "spec:lane-two:review::docs/specs/review.spec.html",
        })
        for slug in ("lane-one", "lane-two"):
            url = next(line.split("review URL: ", 1)[1] for line in second.stdout.splitlines() if line.startswith("review URL: "))
            self.assertEqual(request(url + f"/{slug}/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))

    def test_register_proves_committed_and_uncommitted_specs_absent_at_base(self):
        state = self.work / "state"
        committed = self.repo / "docs/specs/committed.spec.html"
        committed.write_text("<!doctype html><title>committed</title><p>new</p>\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", str(committed)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "add committed spec"], check=True)

        started = self.run_cli(*self.register_args(state, project="committed", slug="committed", spec="committed"), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)

        working = self.repo / "docs/specs/working.spec.html"
        working.write_text("<!doctype html><title>working</title><p>new</p>\n", encoding="utf-8")
        restarted = self.run_cli(*self.register_args(state, project="working", slug="working", spec="working"), state=state)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        url = next(line.split("review URL: ", 1)[1] for line in restarted.stdout.splitlines() if line.startswith("review URL: "))
        for slug, spec in (("committed", "committed"), ("working", "working")):
            query = urllib.parse.urlencode({"path": f"/{slug}/docs/specs/{spec}.spec.html", "base": self.base})
            status, body = request(url + "/api/baseline?" + query)
            self.assertEqual(status, 200)
            baseline = json.loads(body)
            self.assertIsNone(baseline["htmlBase"])
            self.assertIsNone(baseline["html"])

    def test_stop_succeeds_when_a_registered_spec_is_gone(self):
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        pid = self.registry(state)["process"]["pid"]
        self.spec.unlink()
        stopped = self.run_cli("stop", "--state-dir", str(state), state=state)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertFalse(review_host.process_owns_registry(pid, Path(state) / "registry.toml"))

    def test_remove_succeeds_when_registered_spec_file_is_deleted(self):
        """review-service #acceptance-remove-stale-report."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        rid = self.registry(state)["resource"][0]["id"]
        self.spec.unlink()
        removed = self.run_cli("remove", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.registry(state).get("resource", []), [])

    def test_register_keeps_stale_row_and_reports_it(self):
        """review-service #acceptance-stale-skip."""
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state, spec="review"), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        stale_id = self.registry(state)["resource"][0]["id"]
        self.spec.unlink()
        second = self.run_cli(*self.register_args(state, slug="lane2", spec="second"), state=state)
        self.assertEqual(second.returncode, 0, second.stderr)
        rows = self.registry(state)["resource"]
        ids = {row["id"] for row in rows}
        self.assertIn(stale_id, ids, "stale row must be kept in the registry")
        self.assertEqual(len(rows), 2)
        self.assertIn("stale row", second.stderr)

    def test_register_keeps_row_whose_main_clone_is_gone(self):
        """review-service #service-stale: worktree and spec intact, main clone deleted; register and serve both
        report it stale by one rule, and the service keeps serving the new row."""
        state = self.work / "state"
        clone = self.work / "clone"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True)
        linked = self.work / "linked"
        subprocess.run(["git", "-C", str(clone), "worktree", "add", "-q", str(linked)], check=True)
        first = self.run_cli(
            "register", "--state-dir", str(state), "--resource",
            f"linked={linked}:docs/specs/review.spec.html@{self.base}",
            "--owner", "owner", "--checker", "checker", "--cursor-name", ".cursor-test", "--slug", "linked",
            state=state,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        stale_id = self.registry(state)["resource"][0]["id"]
        shutil.rmtree(clone)
        self.assertTrue((linked / "docs/specs/review.spec.html").is_file())
        stopped = self.run_cli("stop", "--state-dir", str(state), state=state)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        # The next register starts the service afresh, so review-serve checks every row itself.
        second = self.run_cli(*self.register_args(state, slug="lane2", spec="second"), state=state)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn(f"stale row {stale_id}: worktree is unreachable", second.stderr)
        document = self.registry(state)
        self.assertIn(stale_id, {row["id"] for row in document["resource"]})
        url = document["process"]["url"].rstrip("/")
        live = next(row for row in document["resource"] if row["id"] != stale_id)
        with urllib.request.urlopen(url + "/" + live["path"], timeout=5) as response:
            self.assertEqual(response.status, 200)

    def test_remove_and_reviewed_skip_another_rows_missing_spec(self):
        """review-service #acceptance-stale-skip: a stale row never blocks remove or reviewed of another row."""
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state, spec="review"), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        stale_id = self.registry(state)["resource"][0]["id"]
        second = self.run_cli(*self.register_args(state, slug="lane2", spec="second"), state=state)
        self.assertEqual(second.returncode, 0, second.stderr)
        live_id = next(row["id"] for row in self.registry(state)["resource"] if row["id"] != stale_id)
        self.spec.unlink()
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", live_id, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        removed = self.run_cli("remove", "--state-dir", str(state), "--id", live_id, state=state)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual([row["id"] for row in self.registry(state)["resource"]], [stale_id])

    def test_reviewed_on_row_missing_spec_fails_before_any_commit(self):
        """A stale row is skipped only when untouched: reviewed of it is rejected before any git write."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        before = self.registry(state)["resource"][0]
        head = self.git("rev-parse", "HEAD")
        self.spec.unlink()
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", before["id"], state=state)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.registry(state)["resource"][0]["base"], before["base"])

    def test_stop_then_register_replaces_resource_and_restarts_server(self):
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        stopped = self.run_cli("stop", "--state-dir", str(state), state=state)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)

        restarted = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertEqual(len(self.registry(state)["resource"]), 1)
        url = next(line.split("review URL: ", 1)[1] for line in restarted.stdout.splitlines() if line.startswith("review URL: "))
        self.assertEqual(request(url + "/ann45/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))

    def test_head_on_a_served_spec_returns_last_modified_at_file_mtime(self):
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        head = urllib.request.Request(self.url(started) + "/ann45/docs/specs/review.spec.html", method="HEAD")
        with urllib.request.urlopen(head, timeout=4) as response:
            modified = response.headers.get("Last-Modified")
        self.assertIsNotNone(modified)
        self.assertEqual(email.utils.parsedate_to_datetime(modified).timestamp(), int(self.spec.stat().st_mtime))

    def test_legacy_registry_loads_without_lifecycle_state(self):
        legacy = self.work / "legacy.toml"
        legacy.write_text(
            f"""[[resource]]
id = "spec:review::docs/specs/review.spec.html"
slug = "legacy"
root = "{self.repo}"
narrow_root = "{self.repo / 'docs'}"
spec = "docs/specs/review.spec.html"
base = "{self.base}"
owner = "owner"
checker = "checker"
lifecycle = "finished"
cursor_name = ".cursor-test"
cursor_snapshot = {{ lines = 0, last = "", sha256 = "" }}
finish_event = ""
""",
            encoding="utf-8",
        )
        process = subprocess.Popen(
            ["python3", str(SERVER_PATH), "--registry", str(legacy), "--bind", "127.0.0.1", "--port", "0", "--host", "127.0.0.1"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        def cleanup_server():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=2)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        self.addCleanup(cleanup_server)
        line = ""
        for _ in range(100):
            if process.stdout:
                line = process.stdout.readline()
            if "http://" in line:
                break
            time.sleep(0.02)
        self.assertIn("http://", line)
        port = int(line.split("http://127.0.0.1:", 1)[1].split()[0])
        self.assertEqual(request(f"http://127.0.0.1:{port}/legacy/docs/specs/review.spec.html")[0], 200)

    def test_private_default_needs_no_approved_ports(self):
        state = self.work / "state"
        self.states.append(state)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("SPEC_CHAT_APPROVED_INGRESS_PORTS", None)
        env.pop("REVIEW_APPROVED_INGRESS_PORTS", None)
        started = subprocess.run(["python3", str(LAUNCHER_PATH), *self.register_args(state)], cwd=ROOT, env=env,
                                 text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
        self.assertEqual(started.returncode, 0, started.stderr)
        process = self.registry(state)["process"]
        self.assertGreater(process["port"], 0)
        self.assertTrue(self.url(started).endswith(f":{process['port']}"))

    def test_public_loopback_is_rejected(self):
        state = self.work / "state"
        result = self.run_cli(*self.register_args(state), "--public", "127.0.0.1", state=state)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not be loopback", result.stderr)
        self.assertFalse((state / "registry.toml").exists())

    def test_bind_choice_is_explicit_then_recorded(self):
        """review-service #acceptance-standalone-public: once made public, a later registration with no flag joins it public."""
        def args(public=None, private=False):
            return review_host.build_parser().parse_args(
                ["register", "--resource", "x", "--owner", "o", "--checker", "c", "--cursor-name", ".c",
                 *(["--public", public] if public else []), *(["--private"] if private else [])])
        self.assertEqual(review_host.select_bind(args(), None), "127.0.0.1")
        self.assertEqual(review_host.select_bind(args(), {"pid": 1, "port": 2}), "127.0.0.1")
        self.assertEqual(review_host.select_bind(args(public="0.0.0.0"), None), "0.0.0.0")
        recorded = {"pid": 1, "port": 2, "bind": "0.0.0.0"}
        self.assertEqual(review_host.select_bind(args(), recorded), "0.0.0.0")
        self.assertEqual(review_host.select_bind(args(private=True), recorded), "127.0.0.1")

    def access(self, **process):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            review_host.print_access({"pid": 1, "port": 45583, **process})
        return out.getvalue(), err.getvalue()

    def test_access_note_names_the_way_in(self):
        """review-service #service-visibility, #service-front: a public bind warns at its listener, a fronted service
        warns at its public base with no tunnel or --public hint, and a private one gives its listener's tunnel."""
        out, err = self.access(bind="0.0.0.0", host="203.0.113.9", url="http://203.0.113.9:45583")
        self.assertIn("0.0.0.0:45583 has no login", err)
        self.assertEqual(out, "")
        base = "https://spec.203-0-113-9.sslip.io"
        for bind in ("127.0.0.1", None):
            out, err = self.access(bind=bind, host="127.0.0.1", url=base, public_base=base)
            self.assertIn(f"{base} has no login", err)
            self.assertEqual(out, "")
        plain = "http://spec.example.invalid"
        out, err = self.access(bind="127.0.0.1", host="127.0.0.1", url=plain, public_base=plain)
        self.assertIn("ssh -L 45583:127.0.0.1:45583 <box>", out)
        self.assertEqual(err, "")

    def test_live_host_keeps_its_bind_and_restarts_on_a_different_one(self):
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        registry = state / "registry.toml"
        process = self.registry(state)["process"]
        registry.write_text(registry.read_text(encoding="utf-8").replace('bind = "127.0.0.1"\n', ""), encoding="utf-8")
        self.assertNotIn("bind", self.registry(state)["process"])
        private = self.run_cli(*self.register_args(state, spec="second"), "--private", state=state,
                               ports=process["port"])
        self.assertEqual(private.returncode, 0, private.stderr)
        self.assertEqual(self.registry(state)["process"], {k: v for k, v in process.items() if k != "bind"})
        self.assertIn("ssh -L", private.stdout)
        proof = outbound_address()
        public = self.run_cli(*self.register_args(state, spec="second"), "--public", "0.0.0.0", "--proof-host", proof,
                              state=state, ports=process["port"])
        self.assertEqual(public.returncode, 0, public.stderr)
        moved = self.registry(state)["process"]
        self.assertEqual((moved["bind"], moved["host"], moved["port"]), ("0.0.0.0", proof, process["port"]))
        self.assertNotEqual(moved["pid"], process["pid"])
        self.assertFalse(review_host.process_owns_registry(process["pid"], registry))
        self.assertEqual(len(self.registry(state)["resource"]), 2)
        self.assertIn("has no login", public.stderr)
        back = self.run_cli(*self.register_args(state), "--private", state=state, ports=self.port())
        self.assertEqual(back.returncode, 0, back.stderr)
        home = self.registry(state)["process"]
        self.assertEqual((home["bind"], home["port"]), ("127.0.0.1", process["port"]))

    def test_visibility_switch_without_a_free_port_leaves_the_live_service_up(self):
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        process = self.registry(state)["process"]
        with socket.socket() as held:
            held.bind(("0.0.0.0", 0))
            held.listen()
            busy = held.getsockname()[1]
            public = self.run_cli(*self.register_args(state, spec="second"), "--public", "0.0.0.0",
                                  "--proof-host", outbound_address(), state=state, ports=busy)
        self.assertNotEqual(public.returncode, 0)
        self.assertIn("no approved ingress port is free", public.stderr)
        self.assertTrue(review_host.process_owns_registry(process["pid"], state / "registry.toml"))
        self.assertEqual(self.registry(state)["process"], process)

    def test_empty_xdg_state_home_is_unset(self):
        args = review_host.build_parser().parse_args(["stop"])
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "", "HOME": str(self.work)}):
            self.assertEqual(review_host.state_dir(args), (self.work / ".local/state/spec-chat/hosting/default").resolve())

    def test_session_key_is_herdr_session_else_default(self):
        """review-service #service-session, #service-location: ${HERDR_SESSION:-default} names the service state."""
        args = review_host.build_parser().parse_args(["stop"])
        hosting = self.work / "xdg/spec-chat/hosting"
        for value, key in (("", "default"), ("alpha", "alpha")):
            with mock.patch.dict(os.environ, {"HERDR_SESSION": value}):
                self.assertEqual(review_host.state_dir(args), (hosting / key).resolve())
        self.assertEqual(review_host.state_dir(args), (hosting / "default").resolve())

    def test_running_url_never_guesses_without_log(self):
        with self.assertRaises(review_host.LauncherError):
            review_host.running_url(self.work / "missing.log")

    def test_running_url_is_the_last_url_the_log_holds(self):
        """review-service #service-log: every start appends, so the running service printed the last URL."""
        log = self.work / "server.log"
        log.write_text("spec-chat review-serve on http://127.0.0.1:1111\nreview-serve: bye\n"
                       "spec-chat review-serve on http://127.0.0.1:2222/\n", encoding="utf-8")
        self.assertEqual(review_host.running_url(log), "http://127.0.0.1:2222")

    def test_start_appends_to_the_log_and_reads_only_its_own_url(self):
        """review-service #service-log: a start keeps every line already in the log and takes the URL it printed,
        never an earlier start's; each line the service writes starts with the UTC instant it was written."""
        state = self.work / "state"
        state.mkdir()
        earlier = "spec-chat review-serve on http://127.0.0.1:1\nreview-serve: an earlier line\n"
        (state / "server.log").write_text(earlier, encoding="utf-8")
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        listener = f"http://127.0.0.1:{self.registry(state)['process']['port']}"
        self.assertEqual(self.url(started), listener)
        log = (state / "server.log").read_text(encoding="utf-8")
        self.assertTrue(log.startswith(earlier), log)
        self.assertIn(f"spec-chat review-serve on {listener}\n", log[len(earlier):])
        written = log[len(earlier):].splitlines()
        self.assertGreaterEqual(len(written), 2, log)
        for line in written:
            self.assertRegex(line, r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z \S")
        self.assertEqual(request(listener + "/ann45/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))

    def test_invalid_port_does_not_start_server(self):
        state = self.work / "invalid"
        result = self.run_cli(*self.register_args(state), state=state, ports="not-a-port")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid approved ingress port", result.stderr)
        self.assertFalse((state / "registry.toml").exists())

    def test_process_stop_requires_registry_path_in_cmdline(self):
        registry = self.work / "registry.toml"
        with mock.patch.object(review_host, "process_cmdline", return_value=["python", "other.py"]):
            self.assertFalse(review_host.process_owns_registry(os.getpid(), registry))

    def url(self, result):
        return next(line.split("review URL: ", 1)[1] for line in result.stdout.splitlines() if line.startswith("review URL: "))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def hand_off(self, state, page="docs/specs/review.spec.html", **body):
        """A human hand-off from the row's served page `page`, a path from the repo top, as the runtime saves one: with
        the version its page showed, the ETag it is served with (review-state #model-fields). Returns that version."""
        document = self.registry(state)
        row, process = document["resource"][0], document["process"]
        url = f"http://{process['host']}:{process['port']}/{row['path'][:-len(row['spec'])]}{page}"
        with urllib.request.urlopen(url, timeout=4) as response:
            version = response.headers["ETag"].strip('"')
        self.save_handoff(page, version=version, **body)
        return version

    def send_comment(self, state, page=None):
        """A comment sent from the first row's served page `page` (its spec by default), as the runtime sends one
        (review-state #live-handoff): the comment, then its own hand-off listing it, each POST /api/events carrying the
        version its page showed, the ETag it is served with (review-state #model-fields). Returns that version."""
        document = self.registry(state)
        row, process = document["resource"][0], document["process"]
        origin = f"http://{process['host']}:{process['port']}"
        served = f"/{row['path'][:-len(row['spec'])]}{page or row['spec']}"
        with urllib.request.urlopen(origin + served, timeout=4) as response:
            version = response.headers["ETag"].strip('"')
        stamp, cid = time.time_ns(), f"u{time.time_ns()}"
        sent = {"actor": "human", "schemaVersion": 1, "createdAt": "2026-12-06T00:00:00Z", "version": version}
        for name, body in (
                (f"{stamp}-comment-{cid}.json", {**sent, "id": cid, "event": "comment", "anchorId": "", "text": "Why?"}),
                (f"{stamp + 1}-handoff-h{cid}.json", {**sent, "id": "h" + cid, "event": "handoff", "events": [cid]})):
            query = urllib.parse.urlencode({"dir": served + ".review", "name": name})
            status, answer = request(f"{origin}/api/events?{query}", method="POST", body=json.dumps(body).encode())
            self.assertEqual((status, json.loads(answer)), (200, {"ok": True, "name": name}))
        return version

    def save_handoff(self, page="docs/specs/review.spec.html", **fields):
        human = self.repo / (page + ".review") / "human"
        human.mkdir(parents=True, exist_ok=True)
        stamp = time.time_ns()
        body = {"id": f"h{stamp}", "event": "handoff", "anchorId": "", "target": None, "text": "", "actor": "human",
                "schemaVersion": 1, **fields}
        (human / f"{stamp}-handoff-h{stamp}.json").write_text(json.dumps(body), encoding="utf-8")

    def baseline(self, state, page="docs/specs/review.spec.html"):
        document = self.registry(state)
        row, process = document["resource"][0], document["process"]
        query = urllib.parse.urlencode({"path": f"/{row['path'][:-len(row['spec'])]}{page}"})
        status, body = request(f"http://{process['host']}:{process['port']}/api/baseline?{query}")
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_reviewed_bases_the_row_on_the_newest_commit_holding_the_version_the_page_showed(self):
        """compared-range #acceptance-reviewed-past, #reviewed-keep: a lane owner commits past the version a reviewer's
        page showed before processing the hand-off of the comment the reviewer sent; the base is the newest commit
        holding that version, so the later change stays a change since it."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        rid = self.registry(state)["resource"][0]["id"]
        self.spec.write_text("<!doctype html><title>review</title><p>shown</p>\n", encoding="utf-8")
        self.send_comment(state)
        self.git("commit", "-qam", "shown")
        (self.repo / "notes.txt").write_text("unrelated\n", encoding="utf-8")
        self.git("add", "notes.txt")
        self.git("commit", "-qm", "unrelated")
        holding = self.git("rev-parse", "HEAD")
        self.spec.write_text("<!doctype html><title>review</title><p>later</p>\n", encoding="utf-8")
        self.git("commit", "-qam", "later")
        head = self.git("rev-parse", "HEAD")
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), head, "no commit: a commit already holds the version")
        self.assertEqual(self.registry(state)["resource"][0]["base"], holding)
        baseline = self.baseline(state)
        self.assertEqual(baseline["base"], holding)
        self.assertEqual(baseline["head"], head)
        self.assertIn("<p>shown</p>", baseline["html"])
        self.assertIn("<p>later</p>", self.spec.read_text(encoding="utf-8"))

    def test_reviewed_bases_a_mockup_hand_off_on_the_commit_holding_the_mockup_it_showed(self):
        """mockups #review-same, #before-base: a mockup hand-off reviews its spec; the one base is the newest commit
        holding the version the mockup's page showed."""
        state = self.work / "state"
        folder = self.repo / "docs/specs/mockups/review"
        folder.mkdir(parents=True)
        mockup = folder / "01-host-page.mockup.html"
        mockup.write_text("<title>Host page - mockup</title><p>shown</p>\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "set")
        holding = self.git("rev-parse", "HEAD")
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        rid = self.registry(state)["resource"][0]["id"]
        self.hand_off(state, events=[])
        self.hand_off(state, "docs/specs/mockups/review/01-host-page.mockup.html", events=[])
        mockup.write_text("<title>Host page - mockup</title><p>later</p>\n", encoding="utf-8")
        self.git("commit", "-qam", "later mockup")
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.registry(state)["resource"][0]["base"], holding)

    def test_reviewed_keeps_the_base_when_nothing_holds_the_version_the_page_showed(self):
        """compared-range #reviewed-keep: a hand-off whose version neither the working file nor a commit on the branch
        holds, or that names none, or no hand-off at all, leaves the row base and says so."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        before = self.registry(state)["resource"][0]
        self.spec.write_text("<!doctype html><title>review</title><p>edited</p>\n", encoding="utf-8")
        head = self.git("rev-parse", "HEAD")
        for fields in (None, {}, {"version": "0" * 64}):
            if fields is not None:
                self.save_handoff(**fields)
            done = self.run_cli("reviewed", "--state-dir", str(state), "--id", before["id"], state=state)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"base {before['base']} kept: neither the working file nor a commit", done.stdout)
            self.assertEqual(self.registry(state)["resource"][0], before)
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertNotEqual(self.git("status", "--porcelain", "--", str(self.spec)), "")

    def test_reregistering_a_row_id_replaces_only_that_row(self):
        state = self.work / "state"
        self.assertEqual(self.run_cli(*self.register_args(state), state=state).returncode, 0)
        self.assertEqual(self.run_cli(*self.register_args(state, spec="second"), state=state).returncode, 0)
        self.spec.write_text("<!doctype html><title>review</title><p>next</p>\n", encoding="utf-8")
        self.git("commit", "-qam", "next")
        args = self.register_args(state)
        args[args.index("--resource") + 1] = f"review={self.repo}:docs/specs/review.spec.html@HEAD"
        again = self.run_cli(*args, state=state)
        self.assertEqual(again.returncode, 0, again.stderr)
        rows = {row["id"]: row for row in self.registry(state)["resource"]}
        self.assertEqual(set(rows), {"spec:ann45:review::docs/specs/review.spec.html",
                                     "spec:ann45:review::docs/specs/second.spec.html"})
        self.assertEqual(rows["spec:ann45:review::docs/specs/review.spec.html"]["base"], self.git("rev-parse", "HEAD"))
        self.assertEqual(rows["spec:ann45:review::docs/specs/second.spec.html"]["base"], self.base)

    def test_second_project_under_a_slug_serves_at_slug_project_spec(self):
        state = self.work / "state"
        other = self.work / "other"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(other)], check=True)
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        args = self.register_args(state, project="sc")
        args[args.index("--resource") + 1] = f"sc={other}:docs/specs/second.spec.html@{self.base}"
        second = self.run_cli(*args, state=state)
        self.assertEqual(second.returncode, 0, second.stderr)
        rows = {row["project"]: row for row in self.registry(state)["resource"]}
        self.assertEqual(rows["review"]["path"], "ann45/docs/specs/review.spec.html")
        self.assertEqual(rows["sc"]["path"], "ann45/sc/docs/specs/second.spec.html")
        url = self.url(second)
        self.assertEqual(request(url + "/ann45/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))
        self.assertEqual(request(url + "/ann45/sc/docs/specs/second.spec.html"), (200, self.second_spec.read_bytes()))

    def legacy_rows(self, state, root, specs, project=None):
        state.mkdir(parents=True, exist_ok=True)
        extra = "" if project is None else f'project = "{project}"\n'
        (state / "registry.toml").write_text("".join(
            f"""[[resource]]
id = "spec:ann45::docs/specs/{spec}.spec.html"
slug = "ann45"
{extra}root = "{root}"
narrow_root = "{root / 'docs'}"
spec = "docs/specs/{spec}.spec.html"
base = "{self.base}"
owner = "owner"
checker = "checker"
cursor_name = ".cursor-test"
""" for spec in specs), encoding="utf-8")

    def test_register_adopts_a_legacy_row_at_the_same_slug_root_and_spec(self):
        state = self.work / "state"
        self.legacy_rows(state, self.repo, ("review", "second"))
        result = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = {row["id"]: row for row in self.registry(state)["resource"]}
        self.assertEqual(set(rows), {"spec:ann45::docs/specs/review.spec.html",
                                     "spec:ann45::docs/specs/second.spec.html"})
        adopted = rows["spec:ann45::docs/specs/review.spec.html"]
        self.assertEqual((adopted["project"], adopted["path"]), ("review", "ann45/docs/specs/review.spec.html"))
        self.assertNotIn("project", rows["spec:ann45::docs/specs/second.spec.html"])
        self.assertEqual(request(self.url(result) + "/ann45/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))

    def test_register_after_adoption_is_idempotent(self):
        state = self.work / "state"
        self.legacy_rows(state, self.repo, ("review", "second"))
        for _ in range(2):
            result = self.run_cli(*self.register_args(state), state=state)
            self.assertEqual(result.returncode, 0, result.stderr)
        rows = {row["id"]: row for row in self.registry(state)["resource"]}
        self.assertEqual(set(rows), {"spec:ann45::docs/specs/review.spec.html",
                                     "spec:ann45::docs/specs/second.spec.html"})
        adopted = rows["spec:ann45::docs/specs/review.spec.html"]
        self.assertEqual((adopted["project"], adopted["path"]), ("review", "ann45/docs/specs/review.spec.html"))

    def test_adopted_row_reregistered_from_a_new_root_keeps_id_and_path(self):
        state = self.work / "state"
        self.legacy_rows(state, self.repo, ("review",))
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        rid = "spec:ann45::docs/specs/review.spec.html"
        for name in ("clone-a", "clone-b"):
            other = self.work / name
            subprocess.run(["git", "clone", "-q", str(self.repo), str(other)], check=True)
            args = self.register_args(state)
            args[args.index("--resource") + 1] = f"review={other}:docs/specs/review.spec.html@{self.base}"
            again = self.run_cli(*args, state=state)
            self.assertEqual(again.returncode, 0, again.stderr)
            rows = self.registry(state)["resource"]
            self.assertEqual([row["id"] for row in rows], [rid])
            self.assertEqual((rows[0]["project"], rows[0]["path"], rows[0]["root"]),
                             ("review", "ann45/docs/specs/review.spec.html", str(other.resolve())))
            if name == "clone-a":
                shutil.rmtree(other)

    def test_empty_string_project_row_is_treated_as_legacy(self):
        state = self.work / "state"
        self.legacy_rows(state, self.repo, ("review",), project="")
        result = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.registry(state)["resource"]
        self.assertEqual([row["id"] for row in rows], ["spec:ann45::docs/specs/review.spec.html"])
        self.assertEqual((rows[0]["project"], rows[0]["path"]), ("review", "ann45/docs/specs/review.spec.html"))

    def test_empty_string_project_row_at_a_different_root_is_untouched(self):
        state = self.work / "state"
        other = self.work / "other"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(other)], check=True)
        self.legacy_rows(state, other, ("review",), project="")
        result = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        ids = {row["id"] for row in self.registry(state)["resource"]}
        self.assertEqual(ids, {"spec:ann45::docs/specs/review.spec.html",
                               "spec:ann45:review::docs/specs/review.spec.html"})

    def test_register_leaves_a_legacy_row_at_a_different_root_untouched(self):
        state = self.work / "state"
        other = self.work / "other"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(other)], check=True)
        self.legacy_rows(state, other, ("review",))
        legacy = self.registry(state)["resource"][0]
        result = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = {row["id"]: row for row in self.registry(state)["resource"]}
        self.assertEqual(rows[legacy["id"]], legacy)
        added = rows["spec:ann45:review::docs/specs/review.spec.html"]
        self.assertEqual((added["root"], added["path"]),
                         (str(self.repo.resolve()), "ann45/review/docs/specs/review.spec.html"))

    def test_reviewed_commits_a_dirty_spec_and_page_defaults_to_the_row_base(self):
        """compared-range #acceptance-reviewed-kept: a comment sent on a working file holding uncommitted edits, once
        processed, bases the row and the page on the new commit holding them; #acceptance-reviewed-kept-clean: one sent
        with no uncommitted edits, on the head commit."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        rid = self.registry(state)["resource"][0]["id"]
        self.spec.write_text("<!doctype html><title>review</title><p>edited</p>\n", encoding="utf-8")
        self.send_comment(state)
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, self.base)
        self.assertEqual(self.git("status", "--porcelain", "--", str(self.spec)), "")
        self.assertEqual(self.registry(state)["resource"][0]["base"], head)
        query = urllib.parse.urlencode({"path": "/ann45/docs/specs/review.spec.html"})
        deadline = time.monotonic() + 3
        while True:
            status, body = request(self.url(started) + "/api/baseline?" + query)
            if json.loads(body).get("base") == head or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual((status, json.loads(body)["base"]), (200, head))
        self.git("commit", "-q", "--allow-empty", "-m", "clean")
        self.send_comment(state)
        clean = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(self.registry(state)["resource"][0]["base"], self.git("rev-parse", "HEAD"))

    def test_reviewed_commits_the_specs_dirty_mockups_with_it_and_never_their_spools(self):
        """mockups #before-base: the spec page and its mockup pages compare against one reviewed base, so a review
        commits the spec's set with it: an edited mockup, a new one, and an image, also when the spec itself is clean;
        the spools beside the mockups stay out, though this repo has no ignore rule for them."""
        state = self.work / "state"
        folder = self.repo / "docs/specs/mockups/review"
        folder.mkdir(parents=True)
        (folder / "01-host-page.mockup.html").write_text("<title>Host page - mockup</title>\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "set")
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        rid = self.registry(state)["resource"][0]["id"]
        (folder / "01-host-page.mockup.html").write_text("<title>Host page - mockup</title><p>edited</p>\n",
                                                          encoding="utf-8")
        (folder / "02-thread-on-phone.mockup.html").write_text("<title>Thread on phone - mockup</title>\n",
                                                                 encoding="utf-8")
        (folder / "avatar.png").write_bytes(b"\x89PNG fixture")
        spool = folder / "01-host-page.mockup.html.review/human"
        spool.mkdir(parents=True)
        (spool / "1000-comment-c1.json").write_text("{}", encoding="utf-8")
        before = self.git("rev-parse", "HEAD")
        self.hand_off(state, events=[])
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, before)
        self.assertEqual(self.registry(state)["resource"][0]["base"], head)
        self.assertEqual(sorted(self.git("show", "--name-only", "--format=", head).splitlines()), [
            "docs/specs/mockups/review/01-host-page.mockup.html", "docs/specs/mockups/review/02-thread-on-phone.mockup.html",
            "docs/specs/mockups/review/avatar.png"])
        self.assertEqual(self.git("status", "--porcelain", "--", str(folder)),
                         "?? docs/specs/mockups/review/01-host-page.mockup.html.review/")
        self.spec.write_text("<!doctype html><title>review</title><p>edited</p>\n", encoding="utf-8")
        (folder / "02-thread-on-phone.mockup.html").unlink()
        self.hand_off(state, events=[])
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(self.git("show", "--name-only", "--format=", "HEAD").splitlines()), [
            "docs/specs/mockups/review/02-thread-on-phone.mockup.html", "docs/specs/review.spec.html"])

    def test_reviewed_records_no_acceptance_and_drops_an_old_mark(self):
        """compared-range #acceptance-reviewed-accepted, review-state #live-accept: Accept spec moves the row
        exactly as a sent comment does and leaves no acceptance mark; a row rewrite drops an old one."""
        state = self.work / "state"
        started = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        before = self.registry(state)["resource"][0]
        rid = before["id"]
        self.assertNotIn("accepted", before)
        flagged = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, "--accepted", state=state)
        self.assertNotEqual(flagged.returncode, 0)
        self.assertIn("--accepted", flagged.stderr)
        self.assertEqual(self.registry(state)["resource"][0], before)
        registry = state / "registry.toml"
        text = registry.read_text(encoding="utf-8")
        planted = re.sub(r'^(base = "[^"]*")$', r"\1\naccepted = true", text, count=1, flags=re.M)
        self.assertNotEqual(planted, text)
        registry.write_text(planted, encoding="utf-8")
        self.assertIs(self.registry(state)["resource"][0]["accepted"], True)
        self.spec.write_text("<!doctype html><title>review</title><p>accepted</p>\n", encoding="utf-8")
        self.hand_off(state)
        done = self.run_cli("reviewed", "--state-dir", str(state), "--id", rid, state=state)
        self.assertEqual(done.returncode, 0, done.stderr)
        row = self.registry(state)["resource"][0]
        self.assertNotIn("accepted", row)
        self.assertEqual(row["base"], self.git("rev-parse", "HEAD"))
        untouched = {key: value for key, value in before.items() if key not in {"base", "updated_at"}}
        self.assertEqual({key: row[key] for key in untouched}, untouched)
        self.assertEqual(set(row), set(before))

    def test_process_url_is_the_printed_url_on_start_and_join(self):
        """review-service #published: [process] url equals the printed review URL."""
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        process = self.registry(state)["process"]
        self.assertEqual(process["url"], self.url(first))
        self.assertEqual(process["host"], "127.0.0.1")
        joined = self.run_cli(*self.register_args(state, spec="second"), state=state)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual(self.url(joined), self.url(first))
        self.assertEqual(self.registry(state)["process"], process)

    def lane_env(self):
        xdg = self.work / "xdg"
        default = xdg / "spec-chat/hosting/default"
        if default not in self.states:
            self.states.append(default)
        return {"XDG_STATE_HOME": str(xdg)}, default

    def run_lane(self, *args, env=None, ports=None):
        """The lane command: no --state-dir, host, port, bind, or visibility flag."""
        full = os.environ.copy()
        full.update({"PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
        full["SPEC_CHAT_APPROVED_INGRESS_PORTS"] = str(ports or self.port())
        return subprocess.run(["python3", str(LAUNCHER_PATH), "register", *args], cwd=ROOT, env=full, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)

    def test_lane_command_joins_the_default_service(self):
        """review-service #acceptance-join, #acceptance-published, #acceptance-published-join (the second lane joins the
        running service): stable location, same URL for every lane."""
        env, default = self.lane_env()
        first = self.run_lane("--slug", "lane-one", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("ssh -L", first.stdout)
        second = self.run_lane("--slug", "lane-two", "--owner", "p2", str(self.second_spec), env=env)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.url(second), self.url(first))
        document = self.registry(default)
        self.assertEqual(document["process"]["url"], self.url(first))
        self.assertEqual({row["slug"] for row in document["resource"]}, {"lane-one", "lane-two"})
        self.assertEqual(request(self.url(second) + "/lane-two/docs/specs/second.spec.html"),
                         (200, self.second_spec.read_bytes()))

    def session_env(self, session=None):
        """A lane's environment in a Herdr session, and that session's service state; None is the default session,
        whose panes export no key."""
        env, default = self.lane_env()
        state = default.parent / (session or "default")
        if state not in self.states:
            self.states.append(state)
        return ({**env, "HERDR_SESSION": session} if session else env), state

    def test_named_session_registers_on_its_own_service(self):
        """review-service #acceptance-session-own, #proof-session-first-test."""
        default_env, default = self.session_env()
        first = self.run_lane("--slug", "lane-one", "--owner", "p1", str(self.spec), env=default_env)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.registry(default)
        alpha_env, alpha = self.session_env("alpha")
        joined = self.run_lane("--slug", "lane-two", "--owner", "p1", str(self.second_spec), env=alpha_env)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual([row["slug"] for row in self.registry(alpha)["resource"]], ["lane-two"])
        self.assertEqual(self.registry(alpha)["process"]["url"], self.url(joined))
        self.assertNotEqual(self.url(joined), self.url(first))
        self.assertEqual(self.registry(default), before)
        self.assertEqual(request(self.url(first) + "/lane-one/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))
        self.assertEqual(request(self.url(joined) + "/lane-two/docs/specs/second.spec.html"),
                         (200, self.second_spec.read_bytes()))

    def test_default_session_joins_the_running_service_at_hosting_default(self):
        """review-service #acceptance-session-default: the default key is hosting/default, even when the box links it
        elsewhere, and an empty session key is the default session."""
        env, default = self.session_env()
        linked = self.work / "linked-state"
        linked.mkdir()
        default.parent.mkdir(parents=True)
        default.symlink_to(linked)
        first = self.run_lane("--slug", "lane-one", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        process = self.registry(linked)["process"]
        second = self.run_lane("--slug", "lane-two", "--owner", "p2", str(self.second_spec),
                               env={**env, "HERDR_SESSION": ""})
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.url(second), self.url(first))
        self.assertEqual(self.registry(linked)["process"], process)
        self.assertEqual([row["slug"] for row in self.registry(linked)["resource"]], ["lane-one", "lane-two"])
        self.assertEqual(request(self.url(first) + "/lane-one/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))

    def test_named_session_reads_the_box_wake_provider(self):
        """review-service #acceptance-session-providers: providers plug in once, in the default session's state."""
        env, alpha = self.session_env("alpha")
        waker = FakeWaker(self.work, alpha.parent / "default")
        waker.agent("p1")
        result = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.wake_lines(result), ["wake=verified owner=p1"])
        self.assertEqual([row["owner"] for row in self.registry(alpha)["resource"]], ["p1"])
        self.assertFalse((alpha / "providers").exists())

    def test_wake_reaches_only_the_owner_pane_of_the_specs_session(self):
        """review-service #acceptance-session-wake, #service-session-ids: each service checks and sends in its own
        session, so equal pane ids in two sessions never cross."""
        alpha_env, alpha = self.session_env("alpha")
        beta_env, beta = self.session_env("beta")
        waker = FakeWaker(self.work, alpha.parent / "default")
        waker.agent("p1")
        for env, spec in ((alpha_env, self.spec), (beta_env, self.second_spec)):
            result = self.run_lane("--slug", "lane", "--owner", "p1", str(spec), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.wake_lines(result), ["wake=verified owner=p1"])
        # A comment sent on the spec of the session that started second: a service shared by both would wake from the
        # first.
        self.send_comment(beta)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not waker.says():
            time.sleep(0.2)
        time.sleep(3.5)  # past one more wake poll of both services
        self.assertEqual([said[:2] for said in waker.says()], [["p1", str(self.second_spec)]])
        self.assertEqual(waker.sessions(), ["beta"])

    def test_teardown_in_one_session_keeps_the_other_sessions_row(self):
        """review-service #acceptance-session-remove: remove acts on its caller's session's service alone."""
        alpha_env, alpha = self.session_env("alpha")
        beta_env, beta = self.session_env("beta")
        for env in (alpha_env, beta_env):
            result = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        rid = self.registry(alpha)["resource"][0]["id"]
        kept = self.registry(beta)
        self.assertEqual([row["id"] for row in kept["resource"]], [rid])
        removed = self.run_cli("remove", "--id", rid, state=alpha, env=alpha_env)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.registry(alpha).get("resource", []), [])
        self.assertEqual(self.registry(beta), kept)
        page = kept["process"]["url"] + "/lane/docs/specs/review.spec.html"
        self.assertEqual(request(page), (200, self.spec.read_bytes()))

    def test_dead_service_restarts_on_its_recorded_port_else_another(self):
        """review-service acceptance-restart, acceptance-restart-port-taken."""
        env, default = self.lane_env()
        first = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        recorded = self.registry(default)["process"]
        self.assertEqual(self.run_cli("stop", "--state-dir", str(default), state=default).returncode, 0)
        again = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.url(again), recorded["url"])
        restarted = self.registry(default)["process"]
        self.assertNotEqual(restarted["pid"], recorded["pid"])
        self.assertEqual({k: restarted[k] for k in ("port", "bind", "host")},
                         {k: recorded[k] for k in ("port", "bind", "host")})
        self.assertEqual(self.run_cli("stop", "--state-dir", str(default), state=default).returncode, 0)
        with socket.socket() as holder:
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            holder.bind(("127.0.0.1", recorded["port"]))
            holder.listen()
            moved = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
            self.assertEqual(moved.returncode, 0, moved.stderr)
        process = self.registry(default)["process"]
        self.assertNotEqual(process["port"], recorded["port"])
        self.assertEqual(process["url"], self.url(moved))

    def test_restart_keeps_the_recorded_public_bind_and_proof_host(self):
        args = review_host.build_parser().parse_args(["register", "--owner", "o", "x.spec.html"])
        recorded = {"pid": 1, "port": 2, "bind": "0.0.0.0", "host": "203.0.113.9", "url": "http://203.0.113.9:2"}
        self.assertEqual(review_host.start_plan(args, recorded)[:2], ("0.0.0.0", "203.0.113.9"))
        proof = review_host.build_parser().parse_args(["register", "--owner", "o", "--proof-host", "198.51.100.4",
                                                       "x.spec.html"])
        self.assertEqual(review_host.start_plan(proof, recorded)[:2], ("0.0.0.0", "198.51.100.4"))

    def branch_repo(self, origin="https://example.invalid/org/example.git"):
        """main has the seed; feature adds one commit, so the merge base with main is the seed."""
        if origin:
            self.git("remote", "add", "origin", origin)
        self.git("checkout", "-q", "-b", "feature")
        self.spec.write_text("<!doctype html><title>review</title><p>feature</p>\n", encoding="utf-8")
        self.git("commit", "-qam", "feature")

    def test_plain_spec_path_infers_project_root_and_base(self):
        """review-service acceptance-plain-path."""
        self.branch_repo()
        env, default = self.lane_env()
        nested = self.repo / "docs"
        plain = self.run_lane("--slug", "lane", "--owner", "p1", str(nested / "specs/../specs/review.spec.html"), env=env)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        row = self.registry(default)["resource"][0]
        self.assertEqual((row["project"], row["root"], row["spec"], row["base"]),
                         ("example", str(self.repo.resolve()), "docs/specs/review.spec.html", self.base))
        self.assertEqual((row["owner"], row["checker"]), ("p1", "p1"))
        head = self.git("rev-parse", "HEAD")
        based = self.run_lane("--slug", "lane", "--owner", "p1", "--base", "feature", str(self.spec), env=env)
        self.assertEqual(based.returncode, 0, based.stderr)
        self.assertEqual([r["base"] for r in self.registry(default)["resource"]], [head])

    def test_plain_spec_path_prefers_origin_head_and_falls_back_to_the_directory_name(self):
        self.branch_repo(origin="git@example.invalid:org/other-name.git")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.git("checkout", "-q", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "main moves")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-edit", "main")
        record = review_host.plain_resource(str(self.spec), None)
        self.assertEqual((record[0], record[3]), ("other-name", self.base))
        self.git("remote", "remove", "origin")
        record = review_host.plain_resource(str(self.spec), None)
        self.assertEqual((record[0], record[3]), ("repo", self.git("rev-parse", "main")))

    def test_plain_reregister_keeps_the_reviewed_row_base(self):
        env, default = self.lane_env()
        first = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        rid = self.registry(default)["resource"][0]["id"]
        self.spec.write_text("<!doctype html><title>review</title><p>reviewed</p>\n", encoding="utf-8")
        self.hand_off(default, events=[])
        reviewed = self.run_cli("reviewed", "--state-dir", str(default), "--id", rid, state=default)
        self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
        head = self.git("rev-parse", "HEAD")
        again = self.run_lane("--slug", "lane", "--owner", "p2", str(self.spec), env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        row = self.registry(default)["resource"][0]
        self.assertEqual((row["base"], row["owner"]), (head, "p2"))

    def test_reregister_keeps_every_recorded_field_it_was_not_given(self):
        """One upsert rule: defaults fill only a new row; given flags override; the rest is kept."""
        env, default = self.lane_env()
        first = self.run_lane("--slug", "lane", "--owner", "p1", str(self.spec), env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        new = self.registry(default)["resource"][0]
        self.assertEqual((new["checker"], new["cursor_name"], new["base"]), ("p1", ".cursor-owner", self.base))
        self.assertNotIn("accepted", new)
        rid = new["id"]
        registry = default / "registry.toml"
        registry.write_text(registry.read_text(encoding="utf-8").replace(
            'cursor_name = ".cursor-owner"', 'cursor_name = ".cursor-claude"'), encoding="utf-8")
        self.spec.write_text("<!doctype html><title>review</title><p>reviewed</p>\n", encoding="utf-8")
        self.hand_off(default, events=[])
        done = self.run_cli("reviewed", "--state-dir", str(default), "--id", rid, state=default)
        self.assertEqual(done.returncode, 0, done.stderr)
        head = self.git("rev-parse", "HEAD")
        kept_before = self.registry(default)["resource"][0]
        again = self.run_lane("--slug", "lane", "--owner", "p2", str(self.spec), env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        row = self.registry(default)["resource"][0]
        self.assertEqual((row["cursor_name"], row["checker"], row["base"], row["owner"]),
                         (".cursor-claude", "p1", head, "p2"))
        self.assertEqual((row["path"], row["registered_at"]), (kept_before["path"], kept_before["registered_at"]))
        given = self.run_lane("--slug", "lane", "--owner", "p3", "--checker", "c3", "--cursor-name", ".cursor-p3",
                              "--base", self.base, str(self.spec), env=env)
        self.assertEqual(given.returncode, 0, given.stderr)
        row = self.registry(default)["resource"][0]
        self.assertEqual((row["cursor_name"], row["checker"], row["base"], row["owner"]),
                         (".cursor-p3", "c3", self.base, "p3"))

    def test_spec_outside_any_docs_folder_fails_naming_the_missing_collection(self):
        """review-service #acceptance-plain-path-docs."""
        env, default = self.lane_env()
        loose = self.repo / "specs/loose.spec.html"
        loose.parent.mkdir()
        loose.write_text("<!doctype html><title>loose</title>\n", encoding="utf-8")
        result = self.run_lane("--slug", "lane", "--owner", "p1", str(loose), env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("spec has no docs collection strictly inside its worktree", result.stderr)
        self.assertFalse((default / "registry.toml").exists())

    def test_reserved_slug_fails_naming_it(self):
        """review-service #acceptance-slug-reserved."""
        state = self.work / "state"
        for slug in ("api", "static"):
            result = self.run_cli(*self.register_args(state, slug=slug), state=state)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"invalid or reserved resource slug: {slug}", result.stderr)
        self.assertFalse((state / "registry.toml").exists())

    def test_service_listens_on_a_port_from_the_approved_list(self):
        """review-service #acceptance-ports-list (private here; test_live_host_keeps_its_bind proves public)."""
        state, port = self.work / "state", self.port()
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            started = self.run_cli(*self.register_args(state), state=state, ports=f"{held.getsockname()[1]},{port}")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.registry(state)["process"]["port"], port)
        self.assertTrue(self.url(started).endswith(f":{port}"))

    def test_approved_ports_fall_back_to_the_firewall_allowed_ports(self):
        """review-service #acceptance-ports-firewall: with no approved list, the ports the firewall allows."""
        status = "Status: active\n\nTo  Action  From\n--  ------  ----\n8443/tcp  ALLOW  Anywhere\n22/tcp  ALLOW  Anywhere\n"
        ufw = subprocess.CompletedProcess(("ufw", "status"), 0, stdout=status)
        with mock.patch.object(review_host.subprocess, "run", return_value=ufw):
            self.assertEqual(review_host.approved_ports({}), (8443, 22))

    def test_lane_flags_appear_only_under_box_setup(self):
        """review-service #acceptance-lane-args: the skills name visibility, proof host, state, bind, port, and address
        arguments only under Box setup; the lane command takes none."""
        flags = re.compile(r"--(public|private|proof-host|public-base|shell|unit|state-dir|bind|port|host)(?![\w-])")
        found = []
        for path in sorted((ROOT / "skill").rglob("*.md")):
            heading, fenced = "", False
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith(("```", "~~~")):
                    fenced = not fenced
                elif not fenced and re.match(r"#{1,6} ", line):
                    heading = line
                elif flags.search(line):
                    found.append((path.relative_to(ROOT).as_posix(), heading))
        self.assertTrue(found)
        self.assertEqual(set(found), {("skill/review-spec/SKILL.md", "### Box setup")})
        skill = (ROOT / "skill/review-spec/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("scripts/review-host.py register --slug <lane-key> --owner <pane> <spec path>", skill)

    def test_the_lane_command_names_where_its_prototype_answers(self):
        """review-service #lane-command, mockups #prototype-address: register --help lists --prototype; it names the
        prototype on the registered specs' rows, registering again changes it on the same row and keeps its review, a
        registration without it keeps it, and '' clears it."""
        help_text = self.run_cli("register", "--help")
        self.assertEqual(help_text.returncode, 0, help_text.stderr)
        self.assertIn("--prototype ADDRESS", help_text.stdout)
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state, prototype="http://127.0.0.1:5173/"), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        row = self.registry(state)["resource"][0]
        self.assertEqual(row["prototype"], "http://127.0.0.1:5173")
        again = self.run_cli(*self.register_args(state, prototype="http://127.0.0.1:5174"), state=state)
        self.assertEqual(again.returncode, 0, again.stderr)
        rows = self.registry(state)["resource"]
        self.assertEqual([(r["id"], r["path"], r["registered_at"], r["prototype"]) for r in rows],
                         [(row["id"], row["path"], row["registered_at"], "http://127.0.0.1:5174")])
        kept = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.registry(state)["resource"][0]["prototype"], "http://127.0.0.1:5174")
        cleared = self.run_cli(*self.register_args(state, prototype=""), state=state)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertNotIn("prototype", self.registry(state)["resource"][0])
        for bad in ("127.0.0.1:5173", "ftp://127.0.0.1", "http://127.0.0.1:5173/?x=1"):
            with self.subTest(address=bad):
                refused = self.run_cli(*self.register_args(state, prototype=bad), state=state)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("prototype must be an http(s) address", refused.stderr)
        scope = self.run_cli("register", "--state-dir", str(state), "--slug", "ann46", "--owner", "owner",
                             "--prototype", "http://127.0.0.1:5173", state=state)
        self.assertNotEqual(scope.returncode, 0)
        self.assertIn("give a spec path", scope.stderr)
        # review-service #prototype-proxy: <slug>-prototype is its prototype origin's first label, at most 63 characters.
        fits, long = self.work / "state-fits", self.work / "state-long"
        named = self.run_cli(*self.register_args(fits, slug="a" * 53, prototype="http://127.0.0.1:5173"), state=fits)
        self.assertEqual(named.returncode, 0, named.stderr)
        refused = self.run_cli(*self.register_args(long, slug="a" * 54, prototype="http://127.0.0.1:5173"), state=long)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("too long for a prototype origin", refused.stderr)
        plain = self.run_cli(*self.register_args(long, slug="a" * 54), state=long)
        self.assertEqual(plain.returncode, 0, plain.stderr)

    def test_the_lane_command_names_the_checkout_its_prototype_runs_from(self):
        """review-service #lane-command-prototype-root, #published-rows, mockups #acceptance-prototype-commit-root:
        --prototype-root beside --prototype records the checkout on the row as prototype_root, its absolute path;
        registering again changes it, a registration without it keeps it, '' clears it, and a path that is no directory
        is refused."""
        help_text = self.run_cli("register", "--help")
        self.assertIn("--prototype-root PATH", help_text.stdout)
        state, first, second = self.work / "state", self.work / "checkout-a", self.work / "checkout-b"
        first.mkdir()
        second.mkdir()
        named = self.run_cli(*self.register_args(state, prototype="http://127.0.0.1:5173", prototype_root=str(first) + "/"),
                             state=state)
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertEqual(self.registry(state)["resource"][0]["prototype_root"], str(first.resolve()))
        again = self.run_cli(*self.register_args(state, prototype_root=str(second)), state=state)
        self.assertEqual(again.returncode, 0, again.stderr)
        kept = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        rows = self.registry(state)["resource"]
        self.assertEqual([(r["prototype"], r["prototype_root"]) for r in rows], [("http://127.0.0.1:5173", str(second.resolve()))])
        refused = self.run_cli(*self.register_args(state, prototype_root=str(self.work / "absent")), state=state)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("prototype root must be", refused.stderr)
        cleared = self.run_cli(*self.register_args(state, prototype_root=""), state=state)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertNotIn("prototype_root", self.registry(state)["resource"][0])
        self.assertEqual(self.registry(state)["resource"][0]["prototype"], "http://127.0.0.1:5173")

    def test_proof_rejects_wrong_bytes(self):
        resource = review_host.parse_resource_spec(
            self.resource(), "owner", "checker", ".cursor-test", "ann45", None
        )
        with mock.patch.object(review_host._verify_module, "verify", side_effect=ValueError("served spec bytes differ")):
            with self.assertRaises(review_host.ProofError):
                review_host.prove_resource("http://127.0.0.1:9999", resource)

    def test_public_base_starts_the_published_url_and_every_link(self):
        """review-service #acceptance-public-base: links and [process] url start with the recorded public base; the
        proof still checks the service's own listener."""
        state = self.work / "state"
        base = "https://spec.203-0-113-9.sslip.io"
        first = self.run_cli(*self.register_args(state, public_base=base + "/"), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.url(first), base)
        self.assertIn(f"URL: {base}/ann45/docs/specs/review.spec.html ", first.stdout)
        process = self.registry(state)["process"]
        self.assertEqual((process["url"], process["public_base"]), (base, base))
        listener = f"http://127.0.0.1:{process['port']}"
        self.assertEqual(request(listener + "/ann45/docs/specs/review.spec.html"), (200, self.spec.read_bytes()))
        joined = self.run_cli(*self.register_args(state, slug="other", spec="second"), state=state)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertIn(f"URL: {base}/other/docs/specs/second.spec.html ", joined.stdout)
        self.assertEqual(self.run_cli("stop", "--state-dir", str(state), state=state).returncode, 0)
        again = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.url(again), base)
        cleared = self.run_cli(*self.register_args(state, public_base=""), state=state)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        process = self.registry(state)["process"]
        self.assertEqual(self.url(cleared), f"http://127.0.0.1:{process['port']}")
        self.assertNotIn("public_base", process)

    def test_shell_origins_are_box_setup_recorded_until_cleared(self):
        """review-service #box-setup, shell #shell-setting-rule: --shell names an origin that may hold the
        service's pages as a shell, given again for more; the registry records them, a later register keeps them, and
        '' clears them. The running service reads them with no restart."""
        state = self.work / "state"
        args = self.register_args(state)
        named = self.run_cli(*args, "--shell", "https://Bench.example/", "--shell", "http://127.0.0.1:8090",
                             "--shell", "https://bench.example", state=state)
        self.assertEqual(named.returncode, 0, named.stderr)
        process = self.registry(state)["process"]
        self.assertEqual(process["shells"], ["https://bench.example", "http://127.0.0.1:8090"])
        listener = f"http://127.0.0.1:{process['port']}"
        self.assertEqual(urllib.request.urlopen(listener + "/comments").headers["X-Spec-Chat-Shells"],
                         "https://bench.example http://127.0.0.1:8090")
        kept = self.run_cli(*self.register_args(state, slug="other", spec="second"), state=state)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.registry(state)["process"]["shells"], ["https://bench.example", "http://127.0.0.1:8090"])
        cleared = self.run_cli(*args, "--shell", "", state=state)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertNotIn("shells", self.registry(state)["process"])
        self.assertEqual(urllib.request.urlopen(listener + "/comments").headers["X-Spec-Chat-Shells"], "")
        self.assertEqual(self.run_cli("stop", "--state-dir", str(state), state=state).returncode, 0)

    def test_a_shell_must_be_an_http_origin(self):
        state = self.work / "state"
        for bad in ("bench.example", "ftp://bench.example", "https://bench.example/path", "https://u@bench.example",
                    "https://bench.example/?q=1"):
            result = self.run_cli(*self.register_args(state), "--shell", bad, state=state)
            self.assertEqual(result.returncode, 1, bad)
            self.assertIn("shell must be an http(s) origin", result.stderr)

    def test_public_base_must_be_an_http_address(self):
        state = self.work / "state"
        for bad in ("spec.example.invalid", "ftp://spec.example.invalid", "https://spec.example.invalid/?q=1"):
            result = self.run_cli(*self.register_args(state, public_base=bad), state=state)
            self.assertEqual(result.returncode, 1, bad)
            self.assertIn("public base", result.stderr)
        self.assertFalse((state / "registry.toml").exists())

    def reachable(self, host, port):
        with contextlib.suppress(OSError), socket.create_connection((host, port), 1):
            return True
        return False

    def start_public(self, state, port, env=None, **extra):
        proof = outbound_address()
        started = self.run_cli(*self.register_args(state, **extra), "--public", "0.0.0.0", "--proof-host", proof,
                               state=state, ports=port, env=env)
        self.assertEqual(started.returncode, 0, started.stderr)
        return proof, self.registry(state)["process"]

    def test_https_base_moves_a_public_service_to_loopback_and_clearing_returns_it(self):
        """review-service #acceptance-https-base-loopback, #acceptance-https-base-clear."""
        state, port, base = self.work / "state", self.port(), "https://spec.203-0-113-9.sslip.io"
        proof, public = self.start_public(state, port)
        self.assertEqual((public["bind"], public["port"]), ("0.0.0.0", port))
        fronted = self.run_cli(*self.register_args(state, public_base=base), state=state, ports=port)
        self.assertEqual(fronted.returncode, 0, fronted.stderr)
        process = self.registry(state)["process"]
        self.assertNotEqual(process["pid"], public["pid"])
        self.assertEqual({k: process[k] for k in ("bind", "host", "port", "url", "public_bind", "public_host")},
                         {"bind": "127.0.0.1", "host": "127.0.0.1", "port": port, "url": base,
                          "public_bind": "0.0.0.0", "public_host": proof})
        self.assertTrue(self.reachable("127.0.0.1", port))
        self.assertFalse(self.reachable(proof, port))
        self.assertEqual(self.url(fronted), base)
        joined = self.run_cli(*self.register_args(state, slug="other", spec="second"), state=state, ports=port)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual(self.registry(state)["process"], process)
        for result in (fronted, joined):
            self.assertFronted(result, base)
        cleared = self.run_cli(*self.register_args(state, public_base=""), state=state, ports=port)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        back = self.registry(state)["process"]
        self.assertEqual({k: back[k] for k in ("bind", "host", "port")}, {"bind": "0.0.0.0", "host": proof, "port": port})
        self.assertFalse({"public_bind", "public_host", "public_base"} & set(back))
        self.assertTrue(self.reachable(proof, port))
        self.assertIn("has no login", cleared.stderr)

    def test_fronted_service_keeps_visibility_changes_and_a_plain_base_returns_it(self):
        """review-service #service-front: --private or --public while fronted changes only the kept visibility, with
        no restart, and replacing the HTTPS base with one that is not HTTPS returns the service to it."""
        state, port, base = self.work / "state", self.port(), "https://spec.203-0-113-9.sslip.io"
        proof, _ = self.start_public(state, port)
        fronted = self.run_cli(*self.register_args(state, public_base=base), state=state, ports=port)
        self.assertEqual(fronted.returncode, 0, fronted.stderr)
        held = self.registry(state)["process"]
        private = self.run_cli(*self.register_args(state), "--private", state=state, ports=port)
        self.assertEqual(private.returncode, 0, private.stderr)
        self.assertEqual(self.registry(state)["process"],
                         {k: v for k, v in held.items() if k not in ("public_bind", "public_host")})
        self.assertFronted(private, base)
        public = self.run_cli(*self.register_args(state), "--public", "0.0.0.0", "--proof-host", proof, state=state,
                              ports=port)
        self.assertEqual(public.returncode, 0, public.stderr)
        self.assertEqual(self.registry(state)["process"], held)
        self.assertFronted(public, base)
        self.assertFalse(self.reachable(proof, port))
        plain_base = "http://spec.example.invalid"
        plain = self.run_cli(*self.register_args(state, public_base=plain_base), state=state, ports=port)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        back = self.registry(state)["process"]
        self.assertEqual({k: back[k] for k in ("bind", "host", "port", "url")},
                         {"bind": "0.0.0.0", "host": proof, "port": port, "url": plain_base})
        self.assertFalse({"public_bind", "public_host"} & set(back))
        self.assertTrue(self.reachable(proof, port))
        self.assertIn(f"0.0.0.0:{port} has no login", plain.stderr)

    def assertFronted(self, result, base):
        """A fronted service's note warns at its public base, never a tunnel or --public hint."""
        self.assertIn(f"{base} has no login", result.stderr)
        self.assertNotIn("ssh -L", result.stdout)
        self.assertNotIn("--public", result.stdout)

    def test_https_base_start_listens_on_loopback(self):
        """review-service #acceptance-https-base-start: every start, by register or the service manager, takes
        loopback from a recorded public setup with an HTTPS base, including a record written before this rule;
        #acceptance-https-base-restart: the register on the stopped service; #acceptance-published-unit
        (install-spec-chat.py proves the stable location): the service manager's start publishes the link the
        register reported."""
        state, port, base = self.work / "state", self.port(), "https://spec.203-0-113-9.sslip.io"
        env, fake, _ = self.unit_env(state)
        proof, _ = self.start_public(state, port, unit=UNIT, env=env)
        stopped = self.run_cli("stop", "--state-dir", str(state), state=state, env=env)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        registry = state / "registry.toml"
        text = registry.read_text(encoding="utf-8")
        registry.write_text(text.replace("[process]\n", f'[process]\npublic_base = "{base}"\n'), encoding="utf-8")
        again = self.run_cli(*self.register_args(state), state=state, ports=port, env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.calls(fake)[-1], f"systemctl --user restart {UNIT}")
        self.assertFronted(again, base)
        process = self.registry(state)["process"]
        self.assertEqual({k: process[k] for k in ("bind", "host", "port", "url", "public_bind", "public_host")},
                         {"bind": "127.0.0.1", "host": "127.0.0.1", "port": port, "url": base,
                          "public_bind": "0.0.0.0", "public_host": proof})
        self.assertFalse(self.reachable(proof, port))
        # The service manager's own start after a death keeps it on loopback.
        stopped = self.run_cli("stop", "--state-dir", str(state), state=state, env=env)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        subprocess.run(["systemctl", "--user", "start", UNIT], env={**os.environ, **env}, check=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.reachable("127.0.0.1", port):
            time.sleep(0.1)
        served = self.registry(state)["process"]
        self.assertTrue(self.reachable("127.0.0.1", port), "the service manager's start serves")
        self.assertNotEqual(served["pid"], process["pid"], "the record is the service manager's start's own")
        self.assertEqual({k: served[k] for k in ("bind", "host", "port", "url", "public_bind", "public_host")},
                         {"bind": "127.0.0.1", "host": "127.0.0.1", "port": port, "url": base,
                          "public_bind": "0.0.0.0", "public_host": proof})
        self.assertFalse(self.reachable(proof, port))

    def test_plain_base_keeps_the_listener_with_no_restart(self):
        """review-service #acceptance-plain-base-keeps (public), #acceptance-plain-base-keeps-private (private): a public
        base that is not HTTPS moves nothing."""
        private_state = self.work / "private"
        first = self.run_cli(*self.register_args(private_state), state=private_state)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.registry(private_state)["process"]
        plain = self.run_cli(*self.register_args(private_state, public_base="http://spec.example.invalid"),
                             state=private_state)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        after = self.registry(private_state)["process"]
        self.assertEqual({k: after[k] for k in ("pid", "bind", "host", "port")},
                         {k: before[k] for k in ("pid", "bind", "host", "port")})
        state, port = self.work / "public", self.port()
        proof, public = self.start_public(state, port)
        plain = self.run_cli(*self.register_args(state, public_base="http://spec.example.invalid"), state=state,
                             ports=port)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        after = self.registry(state)["process"]
        self.assertEqual({k: after[k] for k in ("pid", "bind", "host", "port")},
                         {k: public[k] for k in ("pid", "bind", "host", "port")})
        self.assertNotIn("public_bind", after)
        self.assertTrue(self.reachable(proof, port))

    def unit_env(self, state, launcher=""):
        """A fake user unit whose ExecStart runs serve, after any launcher words (such as a narrower environment)."""
        config = self.work / "config"
        unit = config / "systemd/user" / UNIT
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(f'[Service]\nExecStart={launcher}"python3" "{LAUNCHER_PATH}" "serve" "--state-dir" "{state}"\n')
        fake = self.work / "fake-systemd"
        env = {"PATH": f"{FAKE_SYSTEMD}:{os.environ['PATH']}", "XDG_CONFIG_HOME": str(config),
               "FAKE_SYSTEMD_DIR": str(fake)}
        return env, fake, unit

    def calls(self, fake):
        path = fake / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_service_unit_starts_restarts_and_stops_the_service(self):
        """review-service #service-unit: a recorded unit runs the service; register and stop go through it."""
        state = self.work / "state"
        env, fake, _ = self.unit_env(state)
        started = self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.calls(fake)[-1], f"systemctl --user restart {UNIT}")
        before = len(self.calls(fake))
        process = self.registry(state)["process"]
        self.assertEqual(process["unit"], UNIT)
        self.assertEqual(process["pid"], int((fake / f"{UNIT}.pid").read_text()))
        self.assertEqual(process["url"], self.url(started))
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, capture_output=True, check=True)
        self.assertEqual(process["commit"], head.stdout.strip())  # serve records it, as a start of its own does
        self.assertEqual(request(self.url(started) + "/ann45/docs/specs/review.spec.html"),
                         (200, self.spec.read_bytes()))

        joined = self.run_cli(*self.register_args(state, slug="other", spec="second"), state=state, env=env)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual(len(self.calls(fake)), before)
        self.assertEqual(self.registry(state)["process"], process)

        # A stop its service manager fails names why in systemctl's own words, and leaves the service running.
        (fake / f"{UNIT}.failing").touch()
        failed = self.run_cli("stop", "--state-dir", str(state), state=state, env=env)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(failed.stderr.strip().splitlines()[-1],
                         f"review-host: error: systemctl --user stop {UNIT} failed: Job for {UNIT} failed because the "
                         f'control process exited with error code. See "systemctl --user status {UNIT}" and '
                         f'"journalctl --user -xeu {UNIT}" for details.')
        self.assertFalse(review_host.process_exited(process["pid"]))
        (fake / f"{UNIT}.failing").unlink()

        stopped = self.run_cli("stop", "--state-dir", str(state), state=state, env=env)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertEqual(self.calls(fake)[-1], f"systemctl --user stop {UNIT}")
        self.assertTrue(review_host.process_exited(process["pid"]))

        again = self.run_cli(*self.register_args(state), state=state, env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.calls(fake)[-1], f"systemctl --user restart {UNIT}")
        restarted = self.registry(state)["process"]
        self.assertNotEqual(restarted["pid"], process["pid"])
        self.assertEqual({k: restarted[k] for k in ("port", "bind", "host", "unit")},
                         {k: process[k] for k in ("port", "bind", "host", "unit")})

    def test_service_unit_takes_over_a_live_own_child(self):
        state = self.work / "state"
        env, fake, _ = self.unit_env(state)
        own = self.run_cli(*self.register_args(state), state=state, env=env)
        self.assertEqual(own.returncode, 0, own.stderr)
        child = self.registry(state)["process"]
        moved = self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertTrue(review_host.process_exited(child["pid"]))
        process = self.registry(state)["process"]
        self.assertEqual((process["unit"], process["port"]), (UNIT, child["port"]))
        self.assertEqual(process["pid"], int((fake / f"{UNIT}.pid").read_text()))

    def stopped_service(self, state):
        """A stopped service whose registry holds two valid rows: ann45's review spec and lane2's second spec."""
        for slug, spec in (("ann45", "review"), ("lane2", "second")):
            result = self.run_cli(*self.register_args(state, slug=slug, spec=spec), state=state)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_cli("stop", "--state-dir", str(state), state=state).returncode, 0)
        return review_host.registry_state(state / "registry.toml")

    def service_manager_start(self, state, rows, process):
        """Record rows in the stopped service's registry, start it as its service manager does, and return what this
        start appended to the service log and the recorded port once it has exited; a service still running after
        the deadline fails the test."""
        review_host.write_registry(state / "registry.toml", rows, process)
        env, fake, _ = self.unit_env(state)
        log = state / "server.log"
        earlier = log.read_text(encoding="utf-8")
        subprocess.run(["systemctl", "--user", "start", UNIT], env={**os.environ, **env}, check=True)
        pid = int((fake / f"{UNIT}.pid").read_text())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not review_host.process_exited(pid):
            time.sleep(0.05)
        self.assertTrue(review_host.process_exited(pid), "the service started on an invalid registry")
        text = log.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(earlier), "a start keeps every line already in the log")
        return text[len(earlier):], self.registry(state)["process"]["port"]

    def assertRefusedStart(self, state, rows, process, report):
        log, port = self.service_manager_start(state, rows, process)
        self.assertIn(f"review-serve: {report}\n", log)
        self.assertNotIn("spec-chat review-serve on", log)
        self.assertFalse(self.reachable("127.0.0.1", port))

    def test_service_manager_start_stops_on_a_duplicate_id(self):
        """review-service #acceptance-registry-duplicate-id, #service-stale: two rows carrying one id stop the
        service before it serves any page, and it names the id, even when one of the two rows is stale."""
        for case in ("valid", "stale"):
            with self.subTest(case=case):
                state = self.work / f"state-{case}"
                rows, process = self.stopped_service(state)
                rows[1]["id"] = rows[0]["id"]
                if case == "stale":
                    self.second_spec.unlink()
                self.assertRefusedStart(state, rows, process, f"duplicate resource identity: {rows[0]['id']}")

    def test_service_manager_start_stops_on_two_rows_at_one_path(self):
        """review-service #acceptance-registry-duplicate-path, #service-stale: two rows at one path stop the
        service before it serves any page, and it names the path, even when one of the two rows is stale."""
        for case in ("valid", "stale"):
            with self.subTest(case=case):
                state = self.work / f"state-{case}"
                rows, process = self.stopped_service(state)
                rows[1]["path"] = rows[0]["path"]
                if case == "stale":
                    self.second_spec.unlink()
                self.assertRefusedStart(state, rows, process, f"duplicate stable resource path: {rows[0]['path']}")

    def test_register_on_a_live_registry_with_two_rows_at_one_path_fails_and_changes_nothing(self):
        """review-service #acceptance-registry-duplicate-register, #service-stale: registering a new spec, or
        re-registering one of the two rows, fails naming the path; the registry and the running service stay as
        they were."""
        state = self.work / "state"
        first = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        registry = state / "registry.toml"
        rows, process = review_host.registry_state(registry)
        duplicate = rows[0]["path"]
        rows.append(rows[0] | {"id": "spec:copy::docs/specs/review.spec.html"})
        review_host.write_registry(registry, rows, process)
        page = process["url"].rstrip("/") + "/" + duplicate
        served = request(page)
        self.assertEqual(served, (200, self.spec.read_bytes()))
        before = registry.read_bytes()
        for args in (self.register_args(state, slug="lane2", spec="second"), self.register_args(state)):
            with self.subTest(args=args):
                result = self.run_cli(*args, state=state)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(result.stderr, f"review-host: error: duplicate stable resource path: {duplicate}\n")
                self.assertEqual(registry.read_bytes(), before)
                self.assertTrue(review_host.process_owns_registry(process["pid"], registry))
                self.assertEqual(request(page), served)
                self.assertEqual(request(process["url"].rstrip("/") + "/lane2/docs/specs/second.spec.html")[0], 404)

    def test_unit_start_appends_its_url_to_the_service_log(self):
        """review-service #acceptance-log-unit, #service-log: a start through the unit appends what the service
        prints, its URL included, after every line already in the log."""
        state = self.work / "state"
        state.mkdir()
        env, fake, _ = self.unit_env(state)
        earlier = "review-serve: a line the log already held\n"
        (state / "server.log").write_text(earlier, encoding="utf-8")
        started = self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.calls(fake)[-1], f"systemctl --user restart {UNIT}")
        log = (state / "server.log").read_text(encoding="utf-8")
        self.assertTrue(log.startswith(earlier), log)
        self.assertIn(f"spec-chat review-serve on {self.url(started)}\n", log[len(earlier):])
        self.assertNotIn("spec-chat review-serve on", (fake / f"{UNIT}.log").read_text())

    def test_failed_start_keeps_the_running_services_log(self):
        """review-service #acceptance-log-kept, #service-log: starting the service again while it holds its port
        fails, and the log still holds every line the running service wrote, followed by that start's error."""
        state = self.work / "state"
        env, fake, _ = self.unit_env(state)
        started = self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env)
        self.assertEqual(started.returncode, 0, started.stderr)
        process = self.registry(state)["process"]
        log = state / "server.log"
        written = log.read_text(encoding="utf-8")
        self.assertIn(f"spec-chat review-serve on {self.url(started)}\n", written)
        again = self.run_cli("serve", "--state-dir", str(state), state=state, ports=process["port"], env=env)
        self.assertEqual(again.returncode, 1, again.stdout)
        text = log.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(written), text)
        self.assertTrue(text.endswith("review-host: error: no approved ingress port is free\n"), text)
        self.assertEqual(self.registry(state)["process"], process)
        self.assertEqual(request(self.url(started) + "/ann45/docs/specs/review.spec.html"),
                         (200, self.spec.read_bytes()))

    def test_register_checks_wake_in_the_running_services_environment(self):
        """host-wake #acceptance-register-service-env, #wake-rule-verify: a check that passes in the lane owner's
        shell but fails in the review service's environment reports wake unavailable."""
        state = self.work / "state"
        waker = FakeWaker(self.work, state)
        waker.agent("owner")
        lane_bin = self.work / "lane-bin"
        lane_bin.mkdir()
        tool = lane_bin / "fake-wake-tool"
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        # The provider's check needs a tool only the lane owner's PATH holds, as herdr-wake needs herdr.
        waker.check.write_text('#!/bin/sh\nfake-wake-tool && [ -f "$0.d/owners/$1" ]\n')
        env, fake, _ = self.unit_env(state, launcher='"/usr/bin/env" "PATH=/usr/bin:/bin" ')
        env["PATH"] = f"{lane_bin}:{env['PATH']}"
        lane = subprocess.run([str(waker.check), "owner"], env={**os.environ, **env})
        self.assertEqual(lane.returncode, 0, "the check passes from the lane owner's shell")
        started = self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.wake_lines(started), ["wake=unavailable owner=owner"])
        joined = self.run_cli(*self.register_args(state, slug="other", spec="second"), state=state, env=env)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertEqual(self.wake_lines(joined), ["wake=unavailable owner=owner"])
        self.assertEqual(waker.says(), [], "registration never prompts the owner")

    def test_wake_is_unavailable_when_the_service_environment_cannot_be_read(self):
        """host-wake #wake-rule-verify: no readable service environment means wake unavailable."""
        state = self.work / "state"
        waker = FakeWaker(self.work, state)
        waker.agent("owner")
        self.assertEqual(review_host.wake_status("owner", state, dict(os.environ)), "verified")
        self.assertIsNone(review_host.service_environ(2 ** 22 + 1))
        self.assertEqual(review_host.wake_status("owner", state, review_host.service_environ(2 ** 22 + 1)),
                         "unavailable")

    def test_restart_moves_a_running_service_onto_its_recorded_setup_and_leaves_a_stopped_one_stopped(self):
        """review-service #service-after-pull: a clean stop and a start on the recorded setup (here an HTTPS public
        base and its port), proven by the status route; a stopped service stays stopped."""
        state, port, base = self.work / "state", self.port(), "https://spec.203-0-113-9.sslip.io"
        started = self.run_cli(*self.register_args(state, public_base=base), state=state, ports=port)
        self.assertEqual(started.returncode, 0, started.stderr)
        before = self.registry(state)
        restarted = self.run_cli("restart", "--state-dir", str(state), state=state, ports=port)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertRegex(restarted.stdout, r"review service restarted: its status route answers, up \d+s\n")
        after = self.registry(state)
        self.assertNotEqual(after["process"]["pid"], before["process"]["pid"])
        self.assertTrue(review_host.process_exited(before["process"]["pid"]))
        self.assertEqual({k: v for k, v in after["process"].items() if k != "pid"},
                         {k: v for k, v in before["process"].items() if k != "pid"})
        self.assertEqual(after["resource"], before["resource"])
        self.assertEqual(after["process"]["url"], base)
        self.assertTrue(self.reachable("127.0.0.1", port))

        self.assertEqual(self.run_cli("stop", "--state-dir", str(state), state=state).returncode, 0)
        stopped = self.run_cli("restart", "--state-dir", str(state), state=state, ports=port)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertIn("stays stopped", stopped.stdout)
        self.assertEqual(self.registry(state), after)
        self.assertFalse(self.reachable("127.0.0.1", port))

    def test_restart_runs_an_own_service_in_a_transient_unit_outside_the_callers_cgroup(self):
        """review-service #service-after-pull: the restarted service outlives the restart and whatever ran it: with no
        recorded unit, on a box whose user service manager lingers, its server runs in a transient unit of that
        manager."""
        if not review_host.manager_reachable() or not review_host.lingers():
            self.skipTest("no lingering user service manager")
        state, port = self.work / "state", self.port()
        started = self.run_cli(*self.register_args(state), state=state, ports=port)
        self.assertEqual(started.returncode, 0, started.stderr)
        restarted = self.run_cli("restart", "--state-dir", str(state), state=state, ports=port)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        pid = self.registry(state)["process"]["pid"]
        cgroup = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip()
        self.assertRegex(cgroup, r"/run-[^/]+\.scope$")
        self.assertNotEqual(cgroup, Path("/proc/self/cgroup").read_text(encoding="utf-8").strip())
        self.assertTrue(self.reachable("127.0.0.1", port))

    def test_await_status_tries_a_half_written_answer_again(self):
        """review-service #service-after-pull: a status answer cut short is tried again, so the last line names why,
        never a traceback; here the next answer is whole."""
        answered = []

        class Status(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"uptime_seconds": 0}'
                short = 0 if answered else 10
                answered.append(self.path)  # before the answer, so await_status never returns ahead of it
                self.send_response(200)
                self.send_header("Content-Length", str(len(body) + short))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Status)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        uptime = review_host.await_status(f"http://127.0.0.1:{server.server_address[1]}", time.monotonic() - 5)
        self.assertEqual((uptime, answered), (0, ["/api/status", "/api/status"]))

    def test_a_recorded_unit_that_is_gone_is_dropped(self):
        state = self.work / "state"
        env, fake, unit = self.unit_env(state)
        self.assertEqual(self.run_cli(*self.register_args(state, unit=UNIT), state=state, env=env).returncode, 0)
        self.assertEqual(self.run_cli("stop", "--state-dir", str(state), state=state, env=env).returncode, 0)
        unit.unlink()
        again = self.run_cli(*self.register_args(state), state=state, env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        process = self.registry(state)["process"]
        self.assertNotIn("unit", process)
        self.assertNotEqual(self.calls(fake)[-1], f"systemctl --user restart {UNIT}")

    def prototype(self):
        """A running prototype on loopback: its page at its root; its address."""
        page = b"<!doctype html><title>Weekly report</title><p>the prototype's page</p>\n"

        class Prototype(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/" else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Prototype)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def prototype_ports(self, count):
        """A range of `count` loopback ports free now, as box setup names it."""
        for _ in range(50):
            first = self.port()
            if first + count > 65535:
                continue
            with contextlib.ExitStack() as held:
                try:
                    for port in range(first, first + count):
                        sock = held.enter_context(socket.socket())
                        sock.bind(("127.0.0.1", port))
                except OSError:
                    continue
            return f"{first}-{first + count - 1}"
        self.skipTest("no free range of ports")

    def prototype_origins(self, result):
        """Each registered row's prototype origin as registration reports it beside its review link."""
        return [line.rsplit(" prototype=", 1)[1] for line in result.stdout.splitlines()
                if " URL: " in line and " prototype=" in line]

    def test_a_range_of_prototype_ports_serves_each_lanes_prototype_at_a_port_of_it(self):
        """review-service #acceptance-prototype-port: with a range named, registration reports the lane's prototype
        origin as the service's address at a port of the range, and its root answers the prototype's page; another lane
        takes another port, a lane finding the range used up has none, and the private tunnel forwards each port."""
        state, prototype, ports = self.work / "state", self.prototype(), self.prototype_ports(2)
        first, last = map(int, ports.split("-"))
        started = self.run_cli(*self.register_args(state, prototype=prototype, prototype_ports=ports), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        service = self.url(started)
        [origin] = self.prototype_origins(started)
        self.assertRegex(origin, r"^http://127\.0\.0\.1:(\d+)/$")
        port = int(origin.rsplit(":", 1)[1].rstrip("/"))
        self.assertIn(port, (first, last))
        status, body = request(origin)
        self.assertEqual(status, 200)
        self.assertIn(b"the prototype's page", body)
        self.assertIn(f"ssh -L {service.rsplit(':', 1)[1]}:127.0.0.1:{service.rsplit(':', 1)[1]} "
                      f"-L {first}:127.0.0.1:{first} -L {last}:127.0.0.1:{last} <box>", started.stdout)
        other = self.run_cli(*self.register_args(state, slug="ann46", prototype=prototype), state=state)
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertEqual(self.prototype_origins(other), [f"http://127.0.0.1:{first + last - port}/"])
        self.assertIn(b"the prototype's page", request(self.prototype_origins(other)[0])[1])
        used_up = self.run_cli(*self.register_args(state, slug="ann47", prototype=prototype), state=state)
        self.assertEqual(used_up.returncode, 0, used_up.stderr)
        self.assertEqual(self.prototype_origins(used_up), ["none"])
        self.assertEqual({row["slug"]: row.get("prototype_port") for row in self.registry(state)["resource"]},
                         {"ann45": port, "ann46": first + last - port, "ann47": None})

    def test_a_lanes_prototype_port_is_kept_across_registering_again_and_a_restart(self):
        """review-service #acceptance-prototype-port-kept: registering again, then restarting the service, reports
        the same prototype origin, and the restarted service serves the prototype there."""
        state, prototype, ports = self.work / "state", self.prototype(), self.prototype_ports(3)
        first = self.run_cli(*self.register_args(state, prototype=prototype, prototype_ports=ports), state=state)
        self.assertEqual(first.returncode, 0, first.stderr)
        [origin] = self.prototype_origins(first)
        again = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.prototype_origins(again), [origin])
        restarted = self.run_cli("restart", "--state-dir", str(state), state=state)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        after = self.run_cli(*self.register_args(state), state=state)
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(self.prototype_origins(after), [origin])
        self.assertIn(b"the prototype's page", request(origin)[1])

    def test_with_no_range_the_prototype_origin_names_the_slug_before_the_service_host(self):
        """review-service #acceptance-prototype-no-range: with no range named, on a service whose address names a
        host, registration reports the prototype origin as that address with <slug>-prototype. before its host name."""
        state, prototype, base = self.work / "state", self.prototype(), "https://spec.example.test:7400"
        started = self.run_cli(*self.register_args(state, prototype=prototype, public_base=base), state=state)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.prototype_origins(started), ["https://ann45-prototype.spec.example.test:7400/"])
        self.assertNotIn("prototype_port", self.registry(state)["resource"][0])


if __name__ == "__main__":
    unittest.main()
