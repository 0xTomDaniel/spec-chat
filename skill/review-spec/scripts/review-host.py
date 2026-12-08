#!/usr/bin/env python3
"""Register Spec Chat review resources and own their review server."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import http.client
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence


SCRIPT = Path(__file__).resolve()
REPO = SCRIPT.parents[3]
SERVER = SCRIPT.parents[1] / "assets" / "review-serve.py"
SERVER_PATH = str(SERVER.resolve())
VERIFY_SCRIPT = SCRIPT.parent / "verify-review.py"
_verify_spec = importlib.util.spec_from_file_location("spec_chat_verify_review", VERIFY_SCRIPT)
_verify_module = importlib.util.module_from_spec(_verify_spec)
assert _verify_spec.loader is not None
_verify_spec.loader.exec_module(_verify_module)
_serve_spec = importlib.util.spec_from_file_location("spec_chat_review_serve", SERVER)
_serve_module = importlib.util.module_from_spec(_serve_spec)
assert _serve_spec.loader is not None
_serve_spec.loader.exec_module(_serve_module)
SLUG_RE = _serve_module.SLUG_RE
SAFE_CURSOR_RE = re.compile(r"[^/\\]+\Z")
PROCESS_FIELDS = ("pid", "port", "bind", "host", "commit", "url", "public_base", "unit", "shells", "public_bind",
                  "public_host", "prototype_ports")
SETUP_FIELDS = ("public_base", "unit", "shells", "prototype_ports")
# The public visibility and proof host kept while an HTTPS public base holds the listener on loopback.
KEPT_FIELDS = ("public_bind", "public_host")
DEFAULT_CURSOR = ".cursor-owner"
RESOURCE_FIELDS = (
    "id", "slug", "project", "root", "narrow_root", "spec", "path", "base", "prototype", "prototype_root",
    "prototype_port", "owner", "checker", "cursor_name", "test", "registered_at", "updated_at",
)


class LauncherError(RuntimeError):
    pass


class ProofError(LauncherError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run_git(root: Path, *args: str, check: bool = True) -> str:
    try:
        return subprocess.check_output(
            ("git", "-C", str(root), *args), text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        if check:
            raise LauncherError(f"git command failed in {root}: {' '.join(args)}") from exc
        return ""


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(raw)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        raise


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Mapping):
        return "{ " + ", ".join(f"{key} = {toml_value(item)}" for key, item in value.items()) + " }"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    raise TypeError(f"unsupported TOML value: {type(value)!r}")


def dump_registry(process: Mapping[str, Any] | None, records: Sequence[Mapping[str, Any]]) -> str:
    lines: list[str] = []
    if process is not None:
        lines.append("[process]")
        for key in PROCESS_FIELDS:
            if key in process:
                lines.append(f"{key} = {toml_value(process[key])}")
        if records:
            lines.append("")
    for index, record in enumerate(records):
        lines.append("[[resource]]")
        for key in RESOURCE_FIELDS:
            if key in record:
                lines.append(f"{key} = {toml_value(record[key])}")
        if index != len(records) - 1:
            lines.append("")
    return "\n".join(lines) + "\n"


def read_toml(path: Path, *, missing: Any = None) -> Any:
    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except FileNotFoundError:
        if missing is not None:
            return missing
        raise LauncherError(f"missing state file: {path}")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LauncherError(f"invalid TOML state file {path}: {exc}") from exc


def parse_ports(value: str | Sequence[int]) -> tuple[int, ...]:
    tokens = re.split(r"[\s,;]+", value.strip()) if isinstance(value, str) else list(value)
    ports: list[int] = []
    for token in tokens:
        if token == "":
            continue
        try:
            port = int(token)
        except (TypeError, ValueError) as exc:
            raise LauncherError(f"invalid approved ingress port: {token}") from exc
        if not 1 <= port <= 65535:
            raise LauncherError(f"approved ingress port outside TCP range: {port}")
        if port in ports:
            raise LauncherError(f"approved ingress port duplicated: {port}")
        ports.append(port)
    if not ports:
        raise LauncherError("approved ingress ports are not configured")
    return tuple(ports)


def firewall_ports() -> tuple[int, ...] | None:
    try:
        result = subprocess.run(
            ("ufw", "status"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, check=False,
        )
    except OSError:
        return None
    found: list[int] = []
    for line in result.stdout.splitlines():
        match = re.match(r"\s*(\d+)\/tcp(?:\s|$)", line)
        if match and int(match.group(1)) not in found:
            found.append(int(match.group(1)))
    return tuple(found) or None


def approved_ports(environ: Mapping[str, str] | None = None) -> tuple[int, ...]:
    env = os.environ if environ is None else environ
    for name in ("SPEC_CHAT_APPROVED_INGRESS_PORTS", "REVIEW_APPROVED_INGRESS_PORTS"):
        value = env.get(name)
        if value:
            return parse_ports(value)
    values = firewall_ports()
    if values:
        return parse_ports(values)
    raise LauncherError("approved ingress ports are unavailable; configure SPEC_CHAT_APPROVED_INGRESS_PORTS")


def select_port(ports: Sequence[int], bind: str) -> int:
    family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    for port in ports:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind, port))
            return sock.getsockname()[1]  # port 0 resolves to a concrete free port
        except OSError:
            continue
        finally:
            sock.close()
    raise LauncherError("no approved ingress port is free")


def process_cmdline(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def process_owns_registry(pid: Any, registry: Path) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    command = process_cmdline(pid)
    if not command or str(registry.resolve()) not in command:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def process_exited(pid: int) -> bool:
    """Every thread gone or a zombie: only then are its sockets closed (its cmdline empties earlier in exit)."""
    try:
        tasks = list(Path(f"/proc/{pid}/task").iterdir())
    except OSError:
        return True
    for task in tasks:
        try:
            stat = (task / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if stat.rpartition(")")[2].split()[:1] not in (["Z"], ["X"]):
            return False
    return True


def stop_process(pid: int, registry: Path) -> None:
    if not process_owns_registry(pid, registry):
        raise LauncherError("registry process is not running under the recorded review server")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if process_exited(pid):
            return
        time.sleep(0.05)
    raise LauncherError("review server did not stop after SIGTERM")


def path_inside(path: Path, parent: Path, *, strict: bool = False) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return not strict or path != parent


def resource_toplevel(root: Path) -> Path:
    root = root.expanduser().resolve()
    return Path(run_git(root, "rev-parse", "--show-toplevel")).resolve()


def nearest_collection(spec_file: Path, top: Path) -> Path:
    for parent in (spec_file.parent, *spec_file.parents):
        if parent == top:
            break
        if parent.name == "docs":
            return parent
    raise LauncherError("spec has no docs collection strictly inside its worktree")


def resolve_collection(value: str | None, top: Path, spec_file: Path) -> Path:
    if value:
        raw = Path(value).expanduser()
        collection = (raw if raw.is_absolute() else top / raw).resolve()
    else:
        collection = nearest_collection(spec_file, top)
    if not collection.is_dir() or not path_inside(collection, top, strict=True):
        raise LauncherError("collection must be a directory strictly inside the worktree")
    if not path_inside(spec_file, collection, strict=True):
        raise LauncherError("collection does not contain the registered spec")
    return collection


def git_project(top: Path) -> str:
    """The last path part of origin without .git, else the worktree directory name."""
    origin = run_git(top, "remote", "get-url", "origin", check=False).rstrip("/")
    name = re.split(r"[/:]", origin)[-1].removesuffix(".git") if origin else ""
    return name or top.name


def default_base(top: Path) -> str:
    """The merge base of HEAD with the default branch: origin/HEAD, else main."""
    for ref in ("origin/HEAD", "main"):
        base = run_git(top, "merge-base", "HEAD", ref, check=False)
        if base:
            return base
    raise LauncherError(f"cannot infer a base in {top}: no origin/HEAD or main; pass --base <ref>")


def plain_resource(value: str, base: str | None) -> tuple[str, str, str, str]:
    """A plain spec path: (project, root, spec, base) inferred from its Git worktree."""
    spec_file = Path(value).expanduser().resolve()
    if not spec_file.is_file():
        raise LauncherError(f"spec path does not exist: {value}")
    top = resource_toplevel(spec_file.parent)
    if not path_inside(spec_file, top, strict=True):
        raise LauncherError(f"spec path is outside its worktree: {value}")
    return git_project(top), str(top), spec_file.relative_to(top).as_posix(), base or default_base(top)


def parse_resource_spec(value: str, owner: str, checker: str, cursor_name: str,
                        slug: str | None = None, collection: str | None = None) -> dict[str, Any]:
    try:
        project, rest = value.split("=", 1)
        root_text, base = rest.rsplit("@", 1)
        root_text, spec = root_text.split(":", 1)
    except ValueError as exc:
        raise LauncherError("resource must be PROJECT_ID=ROOT:SPEC_PATH@BASE") from exc
    return build_resource(project, root_text, spec, base, owner, checker, cursor_name, slug, collection)


def build_resource(project: str, root_text: str, spec: str, base: str, owner: str, checker: str, cursor_name: str,
                   slug: str | None = None, collection: str | None = None) -> dict[str, Any]:
    if not owner.strip() or not checker.strip() or not cursor_name.strip():
        raise LauncherError("--owner, --checker, and --cursor-name are required")
    if not SAFE_CURSOR_RE.fullmatch(cursor_name) or cursor_name in {".", ".."}:
        raise LauncherError("cursor name must be a single file name")
    project = project.strip()
    base = base.strip()
    if not project or not base or not root_text or not spec:
        raise LauncherError("resource must name project, root, spec, and base")
    top = resource_toplevel(Path(root_text))
    spec = spec.replace("\\", "/")
    spec_path = Path(spec)
    if spec_path.is_absolute() or not spec.endswith(".spec.html"):
        raise LauncherError("resource spec must be a repository-relative *.spec.html path")
    if any(part in {"", ".", ".."} for part in spec_path.parts):
        raise LauncherError("resource spec path escapes its repository")
    spec_file = (top / spec_path).resolve()
    if not path_inside(spec_file, top, strict=True) or not spec_file.is_file():
        raise LauncherError("resource spec does not exist inside the worktree")
    narrow = resolve_collection(collection, top, spec_file)
    selected_slug = (slug or project).strip()
    if not SLUG_RE.fullmatch(selected_slug) or selected_slug in {"api", "static"}:
        raise LauncherError(f"invalid or reserved resource slug: {selected_slug}")
    base = run_git(top, "rev-parse", "--verify", base + "^{commit}")
    return {
        "id": f"spec:{selected_slug}:{project}::{spec}", "slug": selected_slug, "project": project, "root": str(top),
        "narrow_root": str(narrow), "spec": spec, "spec_file": str(spec_file),
        "base": base,
        "owner": owner.strip(), "checker": checker.strip(), "cursor_name": cursor_name,
    }


def build_scope_row(slug: str | None, owner: str, checker: str, cursor_name: str) -> dict[str, Any]:
    """A scope row: a scope and its owner, no spec (comment-layer #scope-row)."""
    if not owner.strip() or not checker.strip() or not cursor_name.strip():
        raise LauncherError("--owner, --checker, and --cursor-name are required")
    if not SAFE_CURSOR_RE.fullmatch(cursor_name) or cursor_name in {".", ".."}:
        raise LauncherError("cursor name must be a single file name")
    slug = (slug or "").strip()
    if not SLUG_RE.fullmatch(slug) or slug in {"api", "static"}:
        raise LauncherError(f"invalid or reserved resource slug: {slug}")
    return {"id": f"scope:{slug}", "slug": slug, "owner": owner.strip(), "checker": checker.strip(),
            "cursor_name": cursor_name}


is_scope_row = _serve_module.is_scope_row  # one definition: the service's, which reads the registry


def registry_record(resource: Mapping[str, Any], old: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """One upsert rule: an existing row keeps every recorded field register was not given; defaults fill only a new row."""
    stamp = now()
    fields = ("id", "slug", "project", "root", "narrow_root", "spec", "path", "base", "prototype", "prototype_root",
              "owner", "checker", "cursor_name")
    defaulted = resource.get("defaulted", ())
    given = {key: resource[key] for key in fields if key in resource and key not in defaulted}
    defaults = {key: resource[key] for key in defaulted}
    result = {"registered_at": stamp, **defaults, **(old or {}), **given, "updated_at": stamp}
    if not result.get("prototype"):  # --prototype '' clears it
        result.pop("prototype", None)
    if not result.get("prototype_root"):  # --prototype-root '' clears it
        result.pop("prototype_root", None)
    if resource.get("test"):
        result["test"] = True
    return result


def row_path(record: Mapping[str, Any]) -> str:
    return record.get("path") or f"{record['slug']}/{record['spec']}"


def stable_path(resource: Mapping[str, Any]) -> str:
    return "/" + row_path(resource)


def assign_path(rows: Sequence[Mapping[str, Any]], resource: dict[str, Any]) -> None:
    """Re-registering a row id keeps its path; a new row is plain unless another project holds the slug.

    A row at the same slug and spec is the same row, keeping its id and path, when it already carries this project
    (an adopted legacy row, at any root) or carries no project and sits at the same resolved root (a legacy row).
    """
    def same(row: Mapping[str, Any]) -> bool:
        if row["slug"] != resource["slug"] or row["spec"].replace("\\", "/") != resource["spec"]:
            return False
        if row.get("project") == resource["project"]:
            return True
        return not row.get("project") and Path(row["root"]).resolve() == Path(resource["root"]).resolve()

    rows = [row for row in rows if not is_scope_row(row)]  # a scope row serves no path
    old = next((row for row in rows if row["id"] == resource["id"]), None) or next(filter(same, rows), None)
    if old:
        resource["id"] = old["id"]
    slug, project, spec = resource["slug"], resource["project"], resource["spec"]
    shared = any(row["slug"] == slug and row.get("project") != project for row in rows)
    resource["path"] = row_path(old) if old else (f"{slug}/{project}/{spec}" if shared else f"{slug}/{spec}")


def require_fields(record: Mapping[str, Any]) -> None:
    required = _serve_module.SCOPE_ROW_FIELDS if is_scope_row(record) else (
        "id", "slug", "root", "narrow_root", "spec", "base", "owner", "checker", "cursor_name")
    missing = [key for key in required if not isinstance(record.get(key), str) or not record[key].strip()]
    if missing:
        raise LauncherError("resource missing required field: " + ", ".join(missing))


def validate_records(records: Sequence[Mapping[str, Any]], touched: Collection[str] = ()) -> None:
    """Structural checks always run. An untouched row whose spec cannot be reached is reported as stale and
    skips filesystem checks (worktree, spec file, base commit); touched rows always get them."""
    ids: set[str] = set()
    stable: set[str] = set()
    for record in records:
        require_fields(record)
        rid = record["id"]
        if rid in ids:
            raise LauncherError(f"duplicate resource identity: {rid}")
        slug = record["slug"]
        if not SLUG_RE.fullmatch(slug) or slug in {"api", "static"}:
            raise LauncherError(f"invalid or reserved resource slug: {slug}")
        if not SAFE_CURSOR_RE.fullmatch(record["cursor_name"]):
            raise LauncherError(f"invalid cursor name: {record['cursor_name']}")
        ids.add(rid)
        if is_scope_row(record):
            continue  # a scope row serves no page: no root, spec, or path to check
        root = Path(record["root"])
        if not root.is_absolute():
            raise LauncherError(f"resource root must be absolute: {rid}")
        spec = record["spec"].replace("\\", "/")
        if spec.startswith("/") or not spec.endswith(".spec.html"):
            raise LauncherError(f"resource spec path is invalid: {spec}")
        reason = None if rid in touched else is_row_stale(record)
        if reason:
            print(f"review-host: warning: stale row {rid}: {reason}", file=sys.stderr)
        else:
            top = resource_toplevel(root)
            if root.resolve() != top:
                raise LauncherError(f"resource root must be worktree toplevel: {rid}")
            narrow = Path(record["narrow_root"]).resolve()
            if not narrow.is_dir() or not path_inside(narrow, top, strict=True):
                raise LauncherError(f"resource collection is invalid: {rid}")
            spec_file = (top / spec).resolve()
            if not path_inside(spec_file, narrow, strict=True) or not spec_file.is_file():
                raise LauncherError(f"resource spec is missing or outside its collection: {rid}")
            run_git(root, "rev-parse", "--verify", record["base"] + "^{commit}")
        key = row_path(record)
        if key in stable:
            raise LauncherError(f"duplicate stable resource path: {key}")
        stable.add(key)


def is_row_stale(record: Mapping[str, Any]) -> str | None:
    """Return a reason when the row's spec cannot be reached, else None: review-serve's one stale rule."""
    return _serve_module.stale_reason(record["root"], record["narrow_root"], record["spec"].replace("\\", "/"))


def read_registry_document(path: Path) -> dict[str, Any]:
    """Structural read only; each command validates the rows it acts on before any write."""
    document = read_toml(path, missing={"resource": []})
    if not isinstance(document, dict):
        raise LauncherError("registry must be a TOML table")
    records = document.get("resource", [])
    if not isinstance(records, list):
        raise LauncherError("registry resource entries must be an array")
    if any(not isinstance(item, dict) for item in records):
        raise LauncherError("registry resource entry must be a table")
    result = [dict(item) for item in records]
    for record in result:
        require_fields(record)
    process = document.get("process")
    if process is not None:
        if not isinstance(process, dict) or not isinstance(process.get("pid"), int) or not isinstance(process.get("port"), int):
            raise LauncherError("registry process must contain integer pid and port")
        bind = process.get("bind")
        if bind is not None and not isinstance(bind, str):
            raise LauncherError("registry process bind must be a string")
        extra = {key: process[key] for key in ("host", "commit", "url", *SETUP_FIELDS, *KEPT_FIELDS)
                 if isinstance(process.get(key), str) and process[key]}
        shells = process.get("shells")
        if isinstance(shells, list) and shells and all(isinstance(shell, str) and shell for shell in shells):
            extra["shells"] = shells
        process = {"pid": process["pid"], "port": process["port"], **({"bind": bind} if bind else {}), **extra}
    return {"resource": result, "process": process}


def code_commit() -> dict[str, str]:
    """[process] commit: the commit this clone's code is at as the service starts, kept for that process across every
    rewrite of the registry (review-service #published-process); none outside Git."""
    commit = run_git(REPO, "rev-parse", "--verify", "HEAD^{commit}", check=False)
    return {"commit": commit} if commit else {}


def write_registry(path: Path, records: Sequence[Mapping[str, Any]], process: Mapping[str, Any] | None = None) -> None:
    cleaned = [{key: record[key] for key in RESOURCE_FIELDS if key in record} for record in records]
    atomic_write(path, dump_registry(process, cleaned))


def prove_resource(public_url: str, resource: Mapping[str, Any]) -> dict[str, Any]:
    exact_base = run_git(
        Path(resource["root"]), "rev-parse", "--verify", resource["base"] + "^{commit}"
    )
    review_url = public_url.rstrip("/") + urllib.parse.quote(stable_path(resource), safe="/")
    review_url += "?focus=changes&base=" + urllib.parse.quote(exact_base, safe="")
    try:
        facts = _verify_module.verify(
            resource["root"], resource["spec_file"], review_url, resource["base"]
        )
    except (OSError, ValueError) as exc:
        raise ProofError(f"review proof failed for {resource['id']}: {exc}") from exc
    return {
        "http_status": 200,
        "bytes_sha256": facts["specSha256"],
        "baseline_commit": facts["base"],
        "verified_at": now(),
    }


def resource_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("specs", nargs="*", metavar="SPEC_PATH",
                        help="a spec path; project, root, and base are inferred from its Git worktree")
    parser.add_argument("--resource", action="append", default=[], metavar="PROJECT_ID=ROOT:SPEC_PATH@BASE")
    parser.add_argument("--base", action="append", help="base ref for plain spec paths; default the merge base "
                                                         "of HEAD with origin/HEAD, else main")
    parser.add_argument("--owner", action="append", required=True)
    parser.add_argument("--checker", action="append", help="default: the owner")
    parser.add_argument("--cursor-name", action="append", help=f"default: {DEFAULT_CURSOR}")
    parser.add_argument("--slug", action="append")
    parser.add_argument("--collection", action="append")


def select_flag(values: Sequence[str] | None, index: int, count: int, name: str, default: str | None = None) -> str | None:
    if not values:
        return default
    if len(values) == 1:
        return values[0]
    if len(values) != count:
        raise LauncherError(f"{name} must be supplied once or once per resource")
    return values[index]


def parse_resources(args: argparse.Namespace) -> list[dict[str, Any]]:
    """--resource entries, then plain spec paths; per-resource flags follow that order. With neither, --slug and
    --owner register a scope row (review-service #lane-command)."""
    count = len(args.resource) + len(args.specs)
    if not count:
        if not args.slug or len(args.slug) != 1 or len(args.owner) != 1 or args.base or args.collection:
            raise LauncherError("name a spec path, --resource PROJECT_ID=ROOT:SPEC_PATH@BASE, or one --slug and "
                                "--owner for a scope row")
        owner = args.owner[0]
        checker = select_flag(args.checker, 0, 1, "--checker", owner)
        cursor = select_flag(args.cursor_name, 0, 1, "--cursor-name", DEFAULT_CURSOR)
        assert checker is not None and cursor is not None
        row = build_scope_row(args.slug[0], owner, checker, cursor)
        row["defaulted"] = tuple(key for key, flag in (("checker", args.checker), ("cursor_name", args.cursor_name))
                                 if not flag)
        return [row]
    if args.base and not args.specs:
        raise LauncherError("--base applies only to plain spec paths")
    result = []
    for index in range(count):
        owner = select_flag(args.owner, index, count, "--owner")
        assert owner is not None
        checker = select_flag(args.checker, index, count, "--checker", owner)
        cursor = select_flag(args.cursor_name, index, count, "--cursor-name", DEFAULT_CURSOR)
        slug = select_flag(args.slug, index, count, "--slug")
        collection = select_flag(args.collection, index, count, "--collection")
        assert checker is not None and cursor is not None
        defaulted = [key for key, flag in (("checker", args.checker), ("cursor_name", args.cursor_name)) if not flag]
        if index < len(args.resource):
            resource = parse_resource_spec(args.resource[index], owner, checker, cursor, slug, collection)
        else:
            plain = index - len(args.resource)
            ref = select_flag(args.base, plain, len(args.specs), "--base")
            resource = build_resource(*plain_resource(args.specs[plain], ref), owner, checker, cursor, slug, collection)
            if ref is None:
                defaulted.append("base")
        resource["defaulted"] = tuple(defaulted)
        result.append(resource)
    return result


LOOPBACK = "127.0.0.1"


def resolved_addresses(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise LauncherError(f"host address cannot be resolved: {host}") from exc
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
        if not addresses:
            raise LauncherError(f"host address cannot be resolved: {host}")
        return addresses


def is_loopback(host: str) -> bool:
    addresses = resolved_addresses(host)
    return all((getattr(address, "ipv4_mapped", None) or address).is_loopback for address in addresses)


def public_host(host: str, *, role: str, allow_wildcard: bool = False) -> str:
    addresses = resolved_addresses(host)
    effective = [getattr(address, "ipv4_mapped", None) or address for address in addresses]
    if any(address.is_loopback for address in effective):
        raise LauncherError(f"public {role} must not be loopback; omit --public for a private page")
    if any(address.is_unspecified for address in effective) and not allow_wildcard:
        raise LauncherError(f"{role} must be a concrete host address")
    return str(next((address for address in addresses if address.version == 4), addresses[0]))


def select_bind(args: argparse.Namespace, process: Mapping[str, Any] | None) -> str:
    """Explicit --public/--private wins; otherwise keep the recorded choice; default private loopback."""
    if args.public:
        return public_host(args.public, role="bind host", allow_wildcard=True)
    if args.private:
        return LOOPBACK
    recorded = (process or {}).get("bind")
    return recorded if recorded else LOOPBACK


def proof_host(args: argparse.Namespace, bind: str) -> str:
    if is_loopback(bind):
        return bind
    selected = args.proof_host or os.environ.get("SPEC_CHAT_PROOF_HOST") or os.environ.get("REVIEW_PROOF_HOST")
    if not selected and bind not in {"0.0.0.0", "::"}:
        selected = bind
    if not selected:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.connect(("8.8.8.8", 80))
                selected = probe.getsockname()[0]
            except OSError as exc:
                raise ProofError("cannot determine proof host; set SPEC_CHAT_PROOF_HOST") from exc
    return public_host(selected, role="proof host")


def bind_ports(bind: str) -> tuple[int, ...]:
    """Public binds need an approved ingress port; loopback takes one if configured, else any free port."""
    if not is_loopback(bind):
        return approved_ports()
    for name in ("SPEC_CHAT_APPROVED_INGRESS_PORTS", "REVIEW_APPROVED_INGRESS_PORTS"):
        if os.environ.get(name):
            return parse_ports(os.environ[name])
    return (0,)


def fronted(base: str | None) -> bool:
    """An HTTPS public base address: the box's HTTPS front proxies to a loopback listener (review-service #service-front)."""
    return bool(base) and base.startswith("https://")


def visibility(process: Mapping[str, Any]) -> dict[str, Any]:
    """The recorded visibility and proof host: the kept public ones while fronted, else the listener's own."""
    if process.get("public_bind"):
        return {"bind": process["public_bind"], "host": process.get("public_host")}
    return {"bind": process.get("bind"), "host": process.get("host")}


def listen_bind(args: argparse.Namespace, process: Mapping[str, Any] | None) -> str:
    """Where the service listens on the given and recorded setup: loopback while fronted, else its visibility."""
    if fronted(setup_fields(process, args).get("public_base")):
        return LOOPBACK
    return select_bind(args, visibility(process or {}))


def start_plan(args: argparse.Namespace, process: Mapping[str, Any] | None) -> tuple[str, str, int | None, dict[str, str]]:
    """Listener bind, proof host, recorded port to try first, and the kept visibility while fronted.

    A service on its recorded visibility keeps its proof host. A changed listener keeps the recorded port only
    where it may take it: any port on loopback, else an approved one."""
    recorded = process or {}
    prior = visibility(recorded)
    shown = select_bind(args, prior)
    same = (prior["bind"] or LOOPBACK) == shown
    shown_host = (prior["host"] if same and not args.proof_host else None) or proof_host(args, shown)
    bind, host = (LOOPBACK, LOOPBACK) if listen_bind(args, process) != shown else (shown, shown_host)
    port = recorded.get("port")
    if port and (recorded.get("bind") or LOOPBACK) != bind and not is_loopback(bind) and port not in approved_ports():
        port = None
    return bind, host, port, ({"public_bind": shown, "public_host": shown_host} if bind != shown else {})


def public_base(value: str) -> str:
    """A box setup public base address: an http(s) URL with a host and no query or fragment; "" clears it."""
    value = value.strip().rstrip("/")
    if not value:
        return ""
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise LauncherError(f"public base must be an http(s) address with a host: {value}")
    return value


def prototype_address(value: str) -> str:
    """A lane's running prototype (mockups #prototype-address): an http(s) address with a host, often on loopback, no
    query or fragment; "" clears it."""
    value = value.strip().rstrip("/")
    if not value:
        return ""
    parts = urllib.parse.urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment
            or parts.username is not None or parts.password is not None):
        raise LauncherError(f"prototype must be an http(s) address with a host, as http://127.0.0.1:5173: {value}")
    return value


def prototype_root(value: str) -> str:
    """The checkout a lane's prototype runs from (review-service #lane-command-prototype-root): an existing directory,
    kept as its absolute real path; "" clears it."""
    if not value.strip():
        return ""
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise LauncherError(f"prototype root must be the checkout the prototype runs from, a directory: {value}")
    return str(path)


def prototype_ports(value: str) -> str:
    """Box setup's prototype ports (review-service #box-setup): <first>-<last>, a range of TCP ports; "" clears it."""
    value = value.strip()
    if not value:
        return ""
    ports = _serve_module.prototype_range(value.replace(" ", ""))
    if not ports:
        raise LauncherError(f"prototype ports must be a range of TCP ports, as 7510-7519: {value}")
    return f"{ports[0]}-{ports[-1]}"


def assign_prototype_ports(rows: Sequence[dict[str, Any]], ports: str | None, bind: str,
                           process: Mapping[str, Any] | None) -> None:
    """review-service #prototype-proxy, by port: a lane takes a free port of the range box setup names when a row of
    its slug first names a prototype, and keeps it while a row names its slug, as each of its rows' prototype_port
    (#published-rows); a lane finding the range used up holds none, and with no range named no row holds one."""
    span = _serve_module.prototype_range(ports)
    held = _serve_module.lane_ports(rows, span)
    taken = {*held.values(), (process or {}).get("port")}
    for row in rows:
        row.pop("prototype_port", None)
        if span and row["slug"] not in held and row.get("prototype") and not is_scope_row(row):
            with contextlib.suppress(LauncherError):  # none free: the range is used up
                held[row["slug"]] = select_port([port for port in span if port not in taken], bind)
                taken.add(held[row["slug"]])
    for row in rows:
        if row["slug"] in held and not is_scope_row(row):
            row["prototype_port"] = held[row["slug"]]


def shell_origins(values: Sequence[str]) -> list[str]:
    """Box setup's shell origins (shell #shell-setting-rule): each an http(s) origin, scheme and host with any
    port, no path, query, or fragment, in the order given, each once; any "" clears them all."""
    if any(not value.strip() for value in values):
        return []
    origins: list[str] = []
    for value in values:
        parts = urllib.parse.urlsplit(value.strip().rstrip("/"))
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.path or parts.query or parts.fragment
                or parts.username is not None or parts.password is not None):
            raise LauncherError(f"shell must be an http(s) origin, as https://host or http://host:port: {value}")
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        if origin not in origins:
            origins.append(origin)
    return origins


def setup_fields(process: Mapping[str, Any] | None, args: argparse.Namespace) -> dict[str, Any]:
    """Public base, service unit, and shell origins: what box setup gave, else what is recorded."""
    recorded = process or {}
    given = {"public_base": args.public_base, "unit": args.unit, "shells": args.shell,
             "prototype_ports": args.prototype_ports}
    values = {key: recorded.get(key) if given[key] is None else given[key] for key in SETUP_FIELDS}
    return {key: value for key, value in values.items() if value}


def listener_url(process: Mapping[str, Any], log_path: Path) -> str:
    """The service's own listener, which the box-side proof checks whatever its public base."""
    if process.get("host"):
        return f"http://{process['host']}:{process['port']}"
    return process.get("url") or running_url(log_path)


def systemctl(*args: str) -> subprocess.CompletedProcess:
    """systemctl --user with no input: its exit code and what it printed; 127, naming why, when it cannot run."""
    command = ("systemctl", "--user", *args)
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    except OSError as exc:
        return subprocess.CompletedProcess(command, 127, "", str(exc))


def systemctl_said(result: subprocess.CompletedProcess) -> str:
    """Why a systemctl --user command failed, as systemctl names it on its error output, on one line; else its exit
    code."""
    return " ".join(line.strip() for line in result.stderr.splitlines() if line.strip()) or (
        f"systemctl exited {result.returncode}")


def manager_reachable() -> bool:
    """The one rule for whether the box's user service manager can be asked: systemctl --user show-environment
    succeeds."""
    return systemctl("show-environment").returncode == 0


def lingers() -> bool:
    """Whether logind keeps this user's service manager running with no login (Linger=yes)."""
    try:
        result = subprocess.run(("loginctl", "show-user", str(os.getuid()), "--property=Linger", "--value"),
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    except OSError:
        return False
    return result.returncode == 0 and result.stdout.strip() == "yes"


def stop_live(process: Mapping[str, Any], registry: Path) -> None:
    """A service under a unit stops through its service manager, a clean stop; an own child by SIGTERM."""
    if process.get("unit"):
        stopped = systemctl("stop", process["unit"])
        if stopped.returncode:
            raise LauncherError(f"systemctl --user stop {process['unit']} failed: {systemctl_said(stopped)}")
        return
    stop_process(process["pid"], registry)


def select_start_port(bind: str, recorded: int | None) -> int:
    if recorded:
        with contextlib.suppress(LauncherError):
            return select_port((recorded,), bind)
    return select_port(bind_ports(bind), bind)


def server_command(registry: Path, bind: str, port: int, host: str) -> list[str]:
    return [str(Path(sys.executable).resolve()), SERVER_PATH, "--registry", str(registry.resolve()),
            "--bind", bind, "--port", str(port), "--host", host]


def state_dir(args: argparse.Namespace) -> Path:
    """--state-dir, else the caller's session's service state (review-service #service-location)."""
    if args.state_dir:
        return Path(args.state_dir).expanduser().resolve()
    return _serve_module.session_state()


def paths(state: Path) -> tuple[Path, Path, Path]:
    return state / "registry.toml", state / "server.log", state / ".state.lock"


@contextlib.contextmanager
def state_lock(state: Path):
    state.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(state / ".state.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def registry_state(path: Path) -> tuple[list[dict[str, Any]], dict[str, int] | None]:
    document = read_registry_document(path)
    return document["resource"], document["process"]


URL_RE = re.compile(r"spec-chat review-serve on (https?://\S+)")


def running_url(log_path: Path) -> str:
    """The server prints its actual URL at each start, appended to its log, so the last one is the running
    service's; without it the bind is unknown, so never guess."""
    if log_path.exists():
        matches = URL_RE.findall(log_path.read_text(encoding="utf-8", errors="replace"))
        if matches:
            return matches[-1].rstrip("/")
    raise LauncherError("cannot read the running review URL from its log; run stop, then register again")


def append_output(log_path: Path) -> None:
    """Point this process's stdout and stderr at the end of the service log (review-service #service-log), so a
    start through the unit, and the server it execs, write there too."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(descriptor, 1)
    os.dup2(descriptor, 2)
    os.close(descriptor)


def service_environ(pid: int) -> dict[str, str] | None:
    """The running service's environment, the one its wake attempts run in; None when it cannot be read."""
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    entries = (entry.partition(b"=") for entry in raw.split(b"\0"))
    return {os.fsdecode(name): os.fsdecode(value) for name, sep, value in entries if sep and name}


def wake_status(owner: str, state: Path, environ: Mapping[str, str] | None) -> str:
    """Report whether the box's wake provider's check resolves the owner in the running service's environment,
    whatever started the service; never prompts it (host-wake #wake-rule-verify, review-service #providers). No
    valid providers/wake.toml, or no readable service environment, means unavailable."""
    commands = _serve_module.wake_provider(_serve_module.providers_state(str(state)))
    if commands is None or environ is None:
        return "unavailable"
    argv = [arg.replace("{owner}", owner).replace("{artifact}", "").replace("{message}", "") for arg in commands[0]]
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True, env=environ)
    except OSError:
        return "unavailable"
    try:
        code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return "unavailable"
    return "verified" if code == 0 else "unavailable"


def print_access(process: Mapping[str, Any]) -> None:
    """How the page is reached: an HTTPS front's public base, else the listener's own bind and port."""
    bind, port, base = process.get("bind"), process["port"], process.get("public_base")
    if fronted(base) or (bind and not is_loopback(bind)):
        where = f"at {base}" if fronted(base) else f"on {bind}:{port}"
        print(f"warning: public review page {where} has no login; anyone who can reach it can read and comment",
              file=sys.stderr)
    else:
        # review-service #prototype-proxy: by port, one more forward per prototype port
        forwards = "".join(f" -L {p}:127.0.0.1:{p}" for p in _serve_module.prototype_range(
            process.get("prototype_ports")) or ())
        print(f"private: loopback only; reach it with ssh -L {port}:127.0.0.1:{port}{forwards} <box>, "
              "or restart with --public <tailscale-address>")


def print_urls(process: Mapping[str, Any], additions: list[dict[str, str]], state: Path) -> None:
    url = process["url"]
    await_prototype_ports(process, additions)
    environ = service_environ(process["pid"])
    print(f"review URL: {url}")
    for item in additions:
        owner = item["owner"]
        wake = wake_status(owner, state, environ)
        where = f"scope {item['slug']}" if is_scope_row(item) else f"URL: {url.rstrip('/')}{stable_path(item)}"
        print(f"{item['id']} {where} wake={wake} owner={owner}{prototype_shown(process, item)}")


def await_prototype_ports(process: Mapping[str, Any], additions: Sequence[Mapping[str, Any]]) -> None:
    """Wait, a few seconds at most, until the service listens at each prototype port the registered rows hold, as it
    does once it reads the registry naming them (review-service #prototype-proxy), so the origin reported answers."""
    deadline = time.monotonic() + 5
    for port in {item["prototype_port"] for item in additions if item.get("prototype_port")}:
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError), socket.create_connection((process["host"], port), 1):
                break
            time.sleep(0.1)


def prototype_shown(process: Mapping[str, Any], item: Mapping[str, Any]) -> str:
    """review-service #lane-command-prototype-root: beside a review link, the lane's prototype origin while its row
    names a prototype, from the service's address (the service's own rule, prototype_origin); none when it has none."""
    if not item.get("prototype"):
        return ""
    by_port = _serve_module.prototype_range(process.get("prototype_ports"))
    port = item.get("prototype_port") if by_port else None
    origin = None if by_port and not port else _serve_module.prototype_origin(process["url"], item["slug"], port)
    return f" prototype={origin or 'none'}"


def prove_resources(listener: str, parsed: Sequence[Mapping[str, Any]]) -> None:
    """Prove each registered spec served; a scope row serves no page, so it has nothing to prove."""
    for item in parsed:
        if not is_scope_row(item):
            prove_resource(listener, item)


def register(args: argparse.Namespace) -> int:
    state = state_dir(args)
    parsed = parse_resources(args)
    if args.public_base is not None:
        args.public_base = public_base(args.public_base)
    if args.shell is not None:
        args.shell = shell_origins(args.shell)
    if args.prototype_ports is not None:
        args.prototype_ports = prototype_ports(args.prototype_ports)
    if args.prototype is not None:
        # review-service #lane-command: the specs' rows name where the lane's prototype answers; again, it changes.
        address = prototype_address(args.prototype)
        for item in parsed:
            if is_scope_row(item):
                raise LauncherError("--prototype names where a lane's specs' prototype runs: give a spec path")
            item["prototype"] = address
    if args.prototype_root is not None:
        # review-service #lane-command-prototype-root: the checkout the prototype runs from; again, it changes.
        checkout = prototype_root(args.prototype_root)
        for item in parsed:
            if is_scope_row(item):
                raise LauncherError("--prototype-root names where a lane's specs' prototype runs from: give a spec path")
            item["prototype_root"] = checkout
    if args.test:
        for item in parsed:
            item["test"] = True
    register_rows(state, args, parsed)
    return 0


def register_rows(state: Path, args: argparse.Namespace, parsed: list[dict[str, Any]], restart: bool = False) -> bool:
    """register's and restart's one sequence: under the state lock, join, start, or prepare a unit start
    (register_locked), putting the registry back on any failure; a prepared unit start runs after the lock
    (start_unit). A restart of a service that is not running does nothing and returns False."""
    registry, log_path, _ = paths(state)
    with state_lock(state):
        if restart:
            _, process = registry_state(registry)
            if not (process and process_owns_registry(process["pid"], registry)):
                return False
        old_bytes = registry.read_bytes() if registry.exists() else None
        try:
            pending = register_locked(args, registry, log_path, parsed, restart)
        except BaseException:
            restore_registry(registry, old_bytes)
            raise
    if pending is not None:
        start_unit(state, old_bytes, parsed, pending)
    return True


def start_unit(state: Path, old_bytes: bytes | None, parsed: Sequence[Mapping[str, Any]],
               pending: tuple[str, int, list[dict[str, Any]]]) -> None:
    """Start a unit start prepared under the lock. The unit's service takes the state lock to record itself, so it
    starts outside the lock; on failure the rows go back to what they were."""
    registry, log_path, _ = paths(state)
    unit, old_pid, additions = pending
    try:
        restarted = systemctl("restart", unit)
        if restarted.returncode:
            raise LauncherError(f"systemctl --user restart {unit} failed: {systemctl_said(restarted)}")
        process = await_unit(registry, old_pid, unit)
        listener = listener_url(process, log_path)
        prove_resources(listener, parsed)
    except BaseException:
        with state_lock(state):
            _, current = registry_state(registry)
            rows = read_registry_document_bytes(old_bytes)
            write_registry(registry, rows, current)
        raise
    print_access(process)
    print_urls(process, additions, state)


def read_registry_document_bytes(data: bytes | None) -> list[dict[str, Any]]:
    if data is None:
        return []
    try:
        document = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    return [dict(row) for row in document.get("resource", []) if isinstance(row, dict)]


def restore_registry(registry: Path, old_bytes: bytes | None) -> None:
    if old_bytes is None:
        with contextlib.suppress(FileNotFoundError):
            registry.unlink()
    else:
        atomic_write(registry, old_bytes.decode("utf-8"))


def await_unit(registry: Path, old_pid: int, unit: str) -> dict[str, Any]:
    """Wait until the unit's service has recorded itself and its listener accepts connections."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        _, process = registry_state(registry)
        if process and process["pid"] != old_pid and process_owns_registry(process["pid"], registry):
            with contextlib.suppress(OSError), socket.create_connection((process["host"], process["port"]), 1):
                return process
        time.sleep(0.1)
    raise LauncherError(f"{unit} did not start; see {paths(registry.parent)[1]}")


def register_locked(args: argparse.Namespace, registry: Path, log_path: Path, parsed: list[dict[str, Any]],
                    restart: bool = False) -> tuple[str, int, list[dict[str, Any]]] | None:
    """Join, start an own child, or prepare a unit start; a unit start is returned to run outside the lock.
    restart moves a live service onto this clone's code on its recorded setup, as any move does."""
    state = registry.parent
    # Rows being replaced may point at a deleted root; only the resulting candidate set is validated.
    existing, process = registry_state(registry)
    additions = []
    for index, item in enumerate(parsed):
        if not is_scope_row(item):
            assign_path(existing + parsed[:index], item)
        old = next((row for row in existing if row["id"] == item["id"]), None)
        additions.append(registry_record(item, old))
        item.update(additions[-1])
    replacement_ids = {item["id"] for item in additions}
    candidate = [item for item in existing if item["id"] not in replacement_ids] + additions
    validate_records(candidate, replacement_ids)
    setup = setup_fields(process, args)
    if args.prototype and not setup.get("prototype_ports"):
        for item in parsed:
            if not _serve_module.prototype_label(item["slug"]):
                # review-service #prototype-proxy: by host name, its prototype origin's first label, <slug>-prototype,
                # is a DNS label
                raise LauncherError(f"slug {item['slug']} is too long for a prototype origin: <slug>-prototype passes "
                                    f"{_serve_module.PROTOTYPE_LABEL_MAX} characters; give --slug a shorter lane key")
    assign_prototype_ports(candidate, setup.get("prototype_ports"), listen_bind(args, process), process)
    unit = setup.get("unit")
    child: subprocess.Popen[str] | None = None
    try:
        live = bool(process and process_owns_registry(process["pid"], registry))
        # A registry without bind is private. An explicit change that moves the listener (visibility, or giving or
        # clearing an HTTPS public base), or a newly given unit, restarts the live server, planned first so a bad
        # bind or proof host leaves it running.
        bind, plan = (process or {}).get("bind") or LOOPBACK, None
        changed = args.public or args.private or args.public_base is not None
        moving = live and (restart or (changed and listen_bind(args, process) != bind)
                           or (process or {}).get("unit") != unit)
        if live and not moving:
            assert process is not None
            listener = listener_url(process, log_path)
            kept = start_plan(args, process)[3] if changed else {k: process[k] for k in KEPT_FIELDS if k in process}
            process = {key: process[key] for key in ("pid", "port", "bind", "host", "commit") if key in process}
            process.update(setup, **kept, url=setup.get("public_base") or listener)
            write_registry(registry, candidate, process)
            prove_resources(listener, parsed)
            print_access(process)
            print_urls(process, additions, state)
            return None
        if unit and systemctl("cat", unit).returncode:
            if args.unit:
                raise LauncherError(f"service unit not found: {unit}")
            del setup["unit"]  # a recorded unit that no longer exists no longer runs the service
            unit = None
        if moving:
            assert process is not None
            plan = start_plan(args, process)
            if not plan[2]:
                # No recorded port this bind may take: pick one while the old service still runs.
                plan = (*plan[:2], select_port(bind_ports(plan[0]), plan[0]), plan[3])
            if not (unit and process.get("unit") == unit):
                stop_live(process, registry)

        bind, host, recorded_port, kept = plan or start_plan(args, process)
        if unit:
            old_pid = (process or {}).get("pid", 0)
            started = {"commit": process["commit"]} if process and process.get("commit") else {}
            write_registry(registry, candidate, {"pid": old_pid, "port": recorded_port or 0, "bind": bind,
                                                 "host": host, **started, **setup, **kept})
            return unit, old_pid, additions
        port = select_start_port(bind, recorded_port)
        write_registry(registry, candidate)
        command = server_command(registry, bind, port, host)
        if restart and lingers() and manager_reachable():
            # A restart outlives the step and whatever ran it: on a box whose user service manager lingers, so outlives
            # the user's last logout, its server runs in a transient unit of that manager, outside the caller's cgroup,
            # so a kill of the caller's never ends it. Without linger, logind stops the manager, and so the unit, at
            # the last logout, so the server starts as before, in the caller's session.
            command = ["systemd-run", "--user", "--scope", "--quiet", "--collect", *command]
        started = code_commit()
        # Appended, so a failed start keeps every line the log holds; only output after this start names its URL.
        with log_path.open("ab") as log:
            start = log.tell()
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + 8
        listener = None
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise LauncherError("review server exited before printing its URL")
            with log_path.open("rb") as log:
                log.seek(start)
                text = log.read().decode("utf-8", errors="replace")
            matches = URL_RE.findall(text)
            if matches:
                listener = matches[-1]
                break
            time.sleep(0.05)
        if not listener:
            raise LauncherError("review server did not print a URL")
        prove_resources(listener, parsed)
        process = {"pid": child.pid, "port": urllib.parse.urlsplit(listener).port or port, "bind": bind,
                   "host": host, **started, **setup, **kept, "url": setup.get("public_base") or listener}
        write_registry(registry, candidate, process)
        print_access(process)
        print_urls(process, additions, state)
        return None
    except BaseException:
        if child is not None and child.poll() is None:
            with contextlib.suppress(OSError):
                os.kill(child.pid, signal.SIGTERM)
            with contextlib.suppress(Exception):
                child.wait(timeout=3)
        raise


# No box setup given: every start takes the recorded setup.
RECORDED_SETUP = argparse.Namespace(public=None, private=False, proof_host=None, public_base=None, unit=None,
                                    shell=None, prototype_ports=None, prototype=None)


def serve(args: argparse.Namespace) -> int:
    """The service manager's entry: start the server in the foreground on the recorded setup, recording itself;
    everything it and the server print is appended to the service log."""
    state = state_dir(args)
    registry, log_path, _ = paths(state)
    append_output(log_path)
    with state_lock(state):
        rows, process = registry_state(registry)
        recorded = process or {}
        bind, host, recorded_port, kept = start_plan(RECORDED_SETUP, process)
        port = select_start_port(bind, recorded_port)
        setup = {key: recorded[key] for key in SETUP_FIELDS if recorded.get(key)}
        listener = f"http://{host}:{port}"
        write_registry(registry, rows, {"pid": os.getpid(), "port": port, "bind": bind, "host": host, **code_commit(),
                                        **setup, **kept, "url": setup.get("public_base") or listener})
    command = server_command(registry, bind, port, host)
    sys.stdout.flush()
    os.execv(command[0], command)
    return 1


def remove(args: argparse.Namespace) -> int:
    """Remove a row; with its scope's last row go the scope's hosted threads (review-service #store-hosted)."""
    state = state_dir(args)
    registry, _, _ = paths(state)
    with state_lock(state):
        records, process = registry_state(registry)
        remaining = [record for record in records if record["id"] != args.id]
        if len(remaining) == len(records):
            raise LauncherError(f"unknown resource id: {args.id}")
        validate_records(remaining)
        write_registry(registry, remaining, process)
        print(f"{args.id}: removed")
        slug = next(record["slug"] for record in records if record["id"] == args.id)
        hosted = state / "comments" / slug
        if not any(record["slug"] == slug for record in remaining) and hosted.exists():
            shutil.rmtree(hosted)
            print(f"{slug}: hosted threads removed")
        return 0


def newest_handoff(root: Path, record: Mapping[str, Any]) -> tuple[str, str | None]:
    """The page of the newest human hand-off among the spec's spool and its set's mockups' (a mockup hand-off reviews
    its spec, mockups #review-same), as a path from the worktree top, and the version that page showed, None when it
    names none; (spec, None) with no hand-off."""
    spec = record["spec"]
    folder = _serve_module.spool.mockup_set(spec)
    pages = [spec, *(f"{folder}/{name}" for name in _serve_module._set_files(str(root / spec), record["narrow_root"]))]
    newest, page, version = "", spec, None
    for candidate in pages:
        try:
            events = _serve_module.spool.read_events(str(root / candidate) + ".review")
        except OSError as exc:
            raise LauncherError(f"cannot read the spool of {candidate}: {exc}") from exc
        for event in events:
            body = event["body"]
            if (event["actor"] == "human" and isinstance(body, dict) and body.get("event") == "handoff"
                    and event["name"] > newest):
                newest, page, version = event["name"], candidate, body.get("version")
    return page, version if isinstance(version, str) else None


def version_at(root: Path, page: str, commit: str | None = None) -> str | None:
    """The version `page` is served at from the working file, or from `commit`; None where it has no such file."""
    try:
        data = (root / page).read_bytes() if commit is None else subprocess.run(
            ("git", "-C", str(root), "show", f"{commit}:{page}"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return _serve_module.page_version(data, str(root / page))


def commit_showing(root: Path, page: str, version: str) -> str | None:
    """The newest commit on the branch, HEAD's first-parent line, whose `page` is `version`: HEAD when the newest
    change of the page made it, else the commit just before the change after the one that made it; None when none."""
    newer = "HEAD"
    for commit in run_git(root, "log", "--first-parent", "--format=%H", "HEAD", "--", page).split():
        if version_at(root, page, commit) == version:
            return run_git(root, "rev-parse", newer)
        newer = commit + "^"
    return None


def reviewed(args: argparse.Namespace) -> int:
    """Human spec review (compared-range #reviewed-keep): set the row base to the newest commit whose page is the
    version the newest hand-off's page showed, committing the spec and its mockup set first when the working file is
    that version, so the spec page and its mockup pages compare against one reviewed base (mockups #before-base) and a
    commit made after it stays a change since it. A version neither holds leaves the base. Records no acceptance: the
    spool's Accept spec hand-off is Spec Chat's only view of it."""
    state = state_dir(args)
    registry, _, _ = paths(state)
    with state_lock(state):
        records, process = registry_state(registry)
        record = next((item for item in records if item["id"] == args.id), None)
        if record is None:
            raise LauncherError(f"unknown resource id: {args.id}")
        if is_scope_row(record):
            raise LauncherError(f"{args.id} is a scope row: it has no spec")
        validate_records(records, {args.id})
        root, spec = Path(record["root"]), record["spec"]
        page, version = newest_handoff(root, record)
        if version is not None and version_at(root, page) == version:
            folder = _serve_module.spool.mockup_set(spec)
            # The set's files, never the spools beside its mockups, even where no ignore rule keeps them out.
            candidates = ((spec,), (folder, f":(exclude){folder}/*.review/*"))
            dirty = [path for pathspec in candidates if run_git(root, "status", "--porcelain", "--", *pathspec)
                     for path in pathspec]
            if dirty:
                run_git(root, "add", "--", *dirty)
                run_git(root, "commit", "-q", "-m", f"docs: human spec review of {spec}", "--", *dirty)
            base = run_git(root, "rev-parse", "HEAD")
        else:
            base = version and commit_showing(root, page, version)
        if not base:
            print(f"{args.id}: base {record['base']} kept: neither the working file nor a commit on the branch holds "
                  f"the version the newest hand-off's page showed")
            return 0
        record["base"] = base
        record["updated_at"] = now()
        write_registry(registry, records, process)
        print(f"{args.id}: base {record['base']}")
        return 0


def review_slug(records: Sequence[Mapping[str, Any]], review: Path, state: Path) -> str | None:
    """The slug whose threads the spool `review` holds: a spec row's, for its spec's spool or a mockup's of its set
    (mockups #review-spool), or a scope's, for its hosted threads, comments/<scope> in the service state; else None."""
    review = review.resolve()
    if review.parent == (state / "comments").resolve():
        return review.name if any(record.get("slug") == review.name for record in records) else None
    for record in records:
        if is_scope_row(record):
            continue
        spec = Path(record["root"]) / record["spec"]
        folder = Path(_serve_module.spool.mockup_set(str(spec)))
        if review == Path(str(spec.resolve()) + ".review") or (
                review.parent == folder.resolve() and review.name.endswith(".mockup.html.review")):
            return record["slug"]
    return None


def stage(args: argparse.Namespace) -> int:
    """threads #stage-tag-source: print the stage the lane of a reply is at now, as the caller's session's review
    service tells a page reading the spool (X-Spec-Chat-Stages), for the agent's reply to carry: with --responds-to, the
    lane the thread holding that message recorded on its comment, so a reply on a thread about another lane's work
    carries that lane's stage; else, or when its comment recorded none, the lane of the spool's threads. Nothing when
    the spool is no row's, the service is not running or does not answer, or that lane has no stage."""
    state = state_dir(args)
    registry, log_path, _ = paths(state)
    try:
        records, process = registry_state(registry)
        slug = review_slug(records, Path(args.review), state)
        if slug is None or not process:
            return 0
        lane = _serve_module.spool.thread_lane(args.review, args.responds_to) if args.responds_to else None
        url = listener_url(process, log_path) + "/api/events?" + urllib.parse.urlencode(
            [("scope", slug)] + ([("lane", lane)] if lane else []))
        with urllib.request.urlopen(url, timeout=5) as response:
            header = response.headers.get(_serve_module.STAGES_HEADER)
        told = json.loads(urllib.parse.unquote(header)) if header else {}
    except (OSError, ValueError, LauncherError):
        return 0
    words = told.get("stages", {}).get(lane or told.get("lane")) if isinstance(told, dict) and isinstance(
        told.get("stages"), dict) else None
    if isinstance(words, str) and words.strip():
        print(" ".join(words.split()))
    return 0


def stop(args: argparse.Namespace) -> int:
    state = state_dir(args)
    registry, _, _ = paths(state)
    with state_lock(state):
        # Stop reads only [process]; resource rows may point at specs gone from their checkout.
        _, process = registry_state(registry)
        if not process:
            raise LauncherError("registry has no running process")
        stop_live(process, registry)
        print("review host stopped")
        return 0


def restart(args: argparse.Namespace) -> int:
    """Restart a running service onto this clone's code on its recorded setup, through its unit when one is
    recorded, else by a clean stop and a start; a service that is not running stays stopped, since its next start
    runs this code (review-service #service-after-pull). Any failure names that the service did not answer on this
    clone's code, and why."""
    began = time.monotonic()
    state = state_dir(args)
    registry, log_path, _ = paths(state)
    try:
        if not register_rows(state, RECORDED_SETUP, [], restart=True):
            print("review service is not running; it stays stopped")
            return 0
        _, process = registry_state(registry)
        uptime = await_status(listener_url(process or {}, log_path), began)
    except LauncherError as exc:
        raise LauncherError(f"the review service did not answer on this clone's code: {exc}") from exc
    print(f"review service restarted: its status route answers, up {uptime}s")
    return 0


def await_status(listener: str, began: float) -> int:
    """Wait until the status route answers with an uptime shorter than the time since began, proving the answering
    service started after it; return that uptime. A refused, broken, or half-written answer is tried again."""
    url = listener.rstrip("/") + "/api/status"
    deadline, uptime = time.monotonic() + 10, None
    while True:
        with contextlib.suppress(OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            with urllib.request.urlopen(url, timeout=2) as response:
                uptime = int(json.loads(response.read())["uptime_seconds"])
            if uptime < time.monotonic() - began:
                return uptime
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    if uptime is None:
        raise LauncherError(f"nothing answered at {url}")
    raise LauncherError(f"{url} still answers from code started before the restart (up {uptime}s)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("register")
    resource_flags(sub)
    sub.add_argument("--state-dir", required=False)
    visibility = sub.add_mutually_exclusive_group()
    visibility.add_argument("--public", metavar="HOST", help="listen on HOST instead of loopback; the page has no login")
    visibility.add_argument("--private", action="store_true", help="listen on loopback even if a public bind is recorded")
    sub.add_argument("--proof-host", help="public proof host when --public binds a wildcard address")
    sub.add_argument("--public-base", metavar="URL",
                     help="box setup: the address every review link starts with, e.g. an HTTPS front; '' clears it")
    sub.add_argument("--unit", metavar="NAME", help="box setup: the systemd user unit that runs the service; '' clears it")
    sub.add_argument("--shell", action="append", metavar="ORIGIN",
                     help="box setup: an origin that may hold the service's pages as a shell; give again for more; "
                          "'' clears them")
    sub.add_argument("--prototype-ports", metavar="FIRST-LAST",
                     help="box setup: the ports lanes' prototypes are served at, each lane's at a port of them; "
                          "without them, at <slug>-prototype. before the service's host name; '' clears them")
    sub.add_argument("--prototype", metavar="ADDRESS",
                     help="where the lane's running prototype answers at its root, e.g. http://127.0.0.1:5173, "
                          "for the specs' prototype mockups, which the service serves at the lane's prototype "
                          "origin, which registration prints; given again, it changes; '' clears it")
    sub.add_argument("--prototype-root", metavar="PATH",
                     help="the checkout the lane's prototype runs from when it is not the spec's worktree, whose "
                          "commit its prototype mockups name; given again, it changes; '' clears it")
    sub.add_argument("--test", action="store_true", default=False,
                     help="register as a test slug; records go to a separate test store")
    sub = commands.add_parser("remove")
    sub.add_argument("--id", required=True)
    sub.add_argument("--state-dir", required=False)
    sub = commands.add_parser("reviewed")
    sub.add_argument("--id", required=True)
    sub.add_argument("--state-dir", required=False)
    sub = commands.add_parser("stage", help="print the stage the lane of a spool's threads is at now, as the "
                                             "session's review service tells it; nothing when it tells none")
    sub.add_argument("review", metavar="REVIEW_DIR", help="a page's spool, <page>.review/, or a scope's hosted threads")
    sub.add_argument("--responds-to", metavar="MESSAGE_ID", required=False,
                     help="the message the reply answers: its thread's recorded lane names the stage")
    sub.add_argument("--state-dir", required=False)
    sub = commands.add_parser("stop")
    sub.add_argument("--state-dir", required=False)
    sub = commands.add_parser("serve", help="run the service in the foreground on its recorded setup (its unit's entry)")
    sub.add_argument("--state-dir", required=False)
    sub = commands.add_parser("restart", help="restart a running service onto this clone's code; a stopped one stays "
                                              "stopped")
    sub.add_argument("--state-dir", required=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "register":
            return register(args)
        if args.command == "remove":
            return remove(args)
        if args.command == "reviewed":
            return reviewed(args)
        if args.command == "serve":
            return serve(args)
        if args.command == "restart":
            return restart(args)
        if args.command == "stage":
            return stage(args)
        return stop(args)
    except LauncherError as exc:
        print(f"review-host: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
