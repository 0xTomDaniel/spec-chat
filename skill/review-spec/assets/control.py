#!/usr/bin/env python3
"""The waiting loop's control claim: one per review root and cursor name (portable-handoffs #wake-loop-portable).

The claim is an fcntl lock on a file of the user's own lock directory, as review-host.py locks its state: what
macOS and Linux both have in Python's standard library, no flock command and no GNU stat.

usage: control.py claim REVIEW_ROOT CURSOR_NAME COMMAND [ARG...]
  Takes the claim and runs COMMAND in this process, holding the claim for COMMAND's life. Exits 5 naming the
  owner when another process holds it, 4 when the lock directory is unsafe.

held(root, cursor) answers whether a loop holds the claim, by trying it without blocking and releasing it at
once; it never takes the claim from its owner (portable-handoffs #wake-claim-read).
"""
import errno
import fcntl
import hashlib
import os
import sys
import time


class Refused(Exception):
    """The claim cannot be taken; the message says why, the code is the exit status."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _directory():
    uid = os.getuid()
    run = "/run/user/%d" % uid
    if os.path.isdir(run) and os.access(run, os.W_OK):
        return os.path.join(run, "spec-chat-review-control")
    return "/tmp/spec-chat-review-control-%d" % uid


def _lock_path(root, cursor):
    key = hashlib.sha256(("%s\n%s" % (os.path.realpath(root), cursor)).encode()).hexdigest()[:32]
    return os.path.join(_directory(), "control-%s.lock" % key)


def _safe_directory():
    directory = _directory()
    if os.path.islink(directory):
        raise Refused(4, "control=manual-resume reason=unsafe-lock-directory; new human chat message required")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if os.stat(directory).st_uid != os.getuid():
        raise Refused(4, "control=manual-resume reason=foreign-lock-directory; new human chat message required")
    os.chmod(directory, 0o700)
    return directory


def _try(descriptor, operation):
    try:
        fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
        return True
    except OSError as error:
        if error.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return False
        raise


def held(root, cursor):
    """True when a loop holds the claim for that review root and cursor name."""
    try:
        descriptor = os.open(_lock_path(root, cursor), os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        if not _try(descriptor, fcntl.LOCK_SH):
            return True
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return False
    finally:
        os.close(descriptor)


def claim(root, cursor):
    """Takes the claim; returns its descriptor, held until every copy of it closes. Raises Refused."""
    _safe_directory()
    descriptor = os.open(_lock_path(root, cursor), os.O_RDWR | os.O_CREAT, 0o600)
    # held() takes a shared lock for an instant: a claim trying then waits that instant out, a loop's never ends.
    for _ in range(10):
        if _try(descriptor, fcntl.LOCK_EX):
            os.ftruncate(descriptor, 0)
            os.write(descriptor, b"pid %d\n" % os.getpid())
            return descriptor
        time.sleep(0.05)
    with os.fdopen(descriptor, encoding="utf-8") as lock:
        owner = lock.read().strip() or "pid unknown"
    raise Refused(5, "review-control: control owner already exists for %s and %s: %s"
                  % (os.path.realpath(root), cursor, owner))


def main(argv):
    if len(argv) < 4 or argv[0] != "claim":
        print("usage: control.py claim REVIEW_ROOT CURSOR_NAME COMMAND [ARG...]", file=sys.stderr)
        return 2
    try:
        descriptor = claim(argv[1], argv[2])
    except Refused as refused:
        print(refused, file=sys.stderr)
        return refused.code
    os.set_inheritable(descriptor, True)
    os.execvp(argv[3], argv[3:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
