"""review-serve.py started as a process binds with no name lookup: on a machine whose resolver blocks reverse lookups
(a macOS runner's mdns_hostbyaddr took 35 s for 127.0.0.1), it listens at once and asks the resolver nothing.

The slow resolver is stubbed into the server's own process by a sitecustomize on its PYTHONPATH."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "skill" / "review-spec" / "assets" / "review-serve.py"
# Each name lookup the process makes is written to the file SLOW_RESOLVER_LOG names, then blocks a minute.
SLOW_RESOLVER = '''import os, socket, time
def _slow(name):
    def lookup(*args, **kwargs):
        with open(os.environ["SLOW_RESOLVER_LOG"], "a") as log:
            log.write("%s%r\\n" % (name, args))
        time.sleep(60)
    return lookup
for _name in ("getfqdn", "gethostbyaddr", "getnameinfo"):
    setattr(socket, _name, _slow(_name))
'''
BOUND = 10  # seconds a server has to listen; the stubbed lookup alone blocks 60


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class BindTest(unittest.TestCase):
    def test_review_serve_listens_at_once_making_no_name_lookup(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(os.path.realpath(temp.name))
        (base / "site").mkdir()
        (base / "site" / "sitecustomize.py").write_text(SLOW_RESOLVER)
        (base / "specs").mkdir()
        (base / "specs" / "page.spec.html").write_text("<!doctype html><title>Page</title><p>Page</p>\n")
        (base / "home").mkdir()
        lookups, log = base / "lookups", base / "server.log"
        env = dict(os.environ, PYTHONPATH=str(base / "site"), SLOW_RESOLVER_LOG=str(lookups), HOME=str(base / "home"))
        port = free_port()
        with open(log, "wb") as out:
            server = subprocess.Popen((sys.executable, str(SERVER), str(base / "specs"), str(port)), env=env,
                                      stdout=out, stderr=subprocess.STDOUT)
        self.addCleanup(server.wait, 5)
        self.addCleanup(server.terminate)

        deadline = time.monotonic() + BOUND
        while "review-serve on http://" not in log.read_text():
            self.assertIsNone(server.poll(), log.read_text())
            self.assertLess(time.monotonic(), deadline, "not listening in %d s; lookups made: %s"
                            % (BOUND, lookups.read_text() if lookups.exists() else "none"))
            time.sleep(0.05)
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=BOUND) as answer:
            self.assertEqual(answer.status, 200)
        self.assertFalse(lookups.exists(), lookups.read_text() if lookups.exists() else "")


if __name__ == "__main__":
    unittest.main()
