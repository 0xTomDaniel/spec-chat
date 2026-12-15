# Criterion: portable-handoffs#acceptance-loop-macos
# Criterion: portable-handoffs#acceptance-loop-macos-second
"""The waiting loop (review-control.sh yielded) on what stock macOS has: no flock command, a stat refusing -c.

A reviewer's comment and its hand-off are posted to a review server on a plain folder, as its page sends them."""
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONTROL = ROOT / "skill" / "review-spec" / "scripts" / "review-control.sh"
SERVER = ROOT / "skill" / "review-spec" / "assets" / "review-serve.py"
PAGE = '<!doctype html><title>Wake</title><script src="./.viz/runtime.js"></script><p data-anchor="a">Wake</p>\n'
# The commands a stock macOS has that the loop may use; flock is not one, and its stat takes no -c.
TOOLS = ("sh", "python3", "dirname", "ls", "grep", "sort", "find", "sleep", "rm", "cat", "mkdir", "chmod", "id",
         "awk", "cksum", "env", "cut", "tr", "sed", "mktemp", "uname")
STOCK_STAT = '#!/bin/sh\nfor a in "$@"; do [ "$a" != -c ] || { echo "stat: illegal option -- c" >&2; exit 1; }; done\nexec %s "$@"\n'


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def until(condition, seconds, what):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for " + what)
        time.sleep(0.05)


class Served:
    """review-serve on the plain folder the reviewer's page is served from."""

    def __init__(self, root, env, log):
        self.port = free_port()
        with open(log, "wb") as out:
            # A server stuck before it listens dumps its threads' stacks on SIGABRT (faulthandler).
            self.process = subprocess.Popen((sys.executable, "-X", "faulthandler", str(SERVER), str(root),
                                             str(self.port)), env=env, stdout=out, stderr=subprocess.STDOUT)

        # It prints its address once it listens; on a failure, what it printed is the reason.
        def listening():
            assert self.process.poll() is None, "review server exited:\n" + log.read_text()
            return "review-serve on http://" in log.read_text()
        try:
            until(listening, 30, "the review server to listen")
        except AssertionError as error:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGABRT)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.process.wait(timeout=5)
            self.stop()
            raise AssertionError("%s\n%s %s; it printed:\n%s" % (error, sys.executable, sys.version,
                                                                 log.read_text())) from None
        except BaseException:
            self.stop()
            raise

    def url(self, route, **params):
        return "http://127.0.0.1:%d%s?%s" % (self.port, route, urllib.parse.urlencode(params))

    def send(self, review, comment):
        """The reviewer's comment and its own hand-off; their file names in the spool."""
        names = []
        for body in ({"event": "comment", "id": comment, "text": "Make the title shorter"},
                     {"event": "handoff", "id": "h-" + comment, "events": [comment]}):
            request = urllib.request.Request(self.url("/api/events", dir=review, actor="human"),
                                             data=json.dumps(body).encode(), method="POST")
            with urllib.request.urlopen(request) as response:
                names.append(json.load(response)["name"])
        return names

    def stop(self):
        self.process.terminate()
        self.process.wait(timeout=5)


class Loop:
    """One `review-control.sh yielded` run, in a process group of its own."""

    def __init__(self, base, docs, cursor, env, label):
        self.out = base / (label + ".out")
        self.err = base / (label + ".err")
        with open(self.out, "wb") as out, open(self.err, "wb") as err:
            self.process = subprocess.Popen((str(CONTROL), "yielded", str(docs), cursor, "30", "1"), env=env,
                                            stdout=out, stderr=err, start_new_session=True)

    def parked(self):
        assert self.process.poll() is None or "control=turn-yielded" in self.out.read_text(), self.err.read_text()
        return "control=turn-yielded" in self.out.read_text()

    def rows(self):
        return [line.split("\t") for line in self.out.read_text().splitlines() if "\t" in line]

    def stop(self):
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
        self.process.wait(timeout=5)


class StockMacLoopTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.docs = self.base / "docs"
        self.page = self.docs / "wake.spec.html"
        (self.docs / "wake.spec.html.review" / "agent").mkdir(parents=True)
        self.page.write_text(PAGE)
        stock = self.base / "bin"
        stock.mkdir()
        for tool in TOOLS:
            found = shutil.which(tool)
            if found:
                (stock / tool).symlink_to(found)
        (stock / "stat").write_text(STOCK_STAT % shutil.which("stat"))
        (stock / "stat").chmod(0o755)
        home = self.base / "home"
        home.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
        self.env = dict(env, PATH=str(stock), HOME=str(home))
        self.assertIsNone(shutil.which("flock", path=self.env["PATH"]))
        self.server = Served(self.docs, self.env, self.base / "server.log")
        self.addCleanup(self.server.stop)

    def loop(self, label):
        loop = Loop(self.base, self.docs, ".cursor-owner", self.env, label)
        self.addCleanup(loop.stop)
        return loop

    def send(self, comment):
        return self.server.send("wake.spec.html.review", comment)

    def test_a_parked_loop_ends_within_5_s_of_a_comment_with_its_batch(self):
        loop = self.loop("first")
        until(loop.parked, 10, "the loop to park")
        names = self.send("c1")
        sent = time.monotonic()
        self.assertEqual(loop.process.wait(timeout=5), 0, loop.err.read_text())
        self.assertLess(time.monotonic() - sent, 5)
        self.assertEqual(loop.rows(), [[str(self.page), name] for name in names])

    def test_a_second_loop_is_refused_naming_the_owner_and_the_first_keeps_waiting(self):
        earlier = self.send("c0")
        (self.docs / "wake.spec.html.review" / ".cursor-owner").write_text("".join(n + "\n" for n in earlier))
        first = self.loop("first")
        until(first.parked, 10, "the first loop to park")
        second = subprocess.run((str(CONTROL), "yielded", str(self.docs), ".cursor-owner", "30", "1"), env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        self.assertEqual(second.returncode, 5, second.stderr)
        self.assertIn("control owner already exists", second.stderr)
        self.assertIn("pid %d" % first.process.pid, second.stderr)
        self.assertNotIn("control=turn-yielded", second.stdout)
        self.assertIsNone(first.process.poll())
        names = self.send("c1")
        self.assertEqual(first.process.wait(timeout=5), 0, first.err.read_text())
        self.assertEqual(first.rows(), [[str(self.page), name] for name in names])


if __name__ == "__main__":
    unittest.main()
