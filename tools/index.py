#!/usr/bin/env python3
"""Check the index, and publish package and core versions into it.

    python3 tools/index.py check [--base REF]
    python3 tools/index.py publish REPOSITORY [COMMIT]
    python3 tools/index.py publish-core ADDRESS [COMMIT]

``check`` validates every record under ``packages/`` and ``core/``. With
``--base`` it also refuses any change to a record that exists at REF:
published versions are immutable. ``publish`` reads ``elisa-package.json``
from a package repository at COMMIT (default: the head of its default
branch), adds the commit, and writes ``packages/NAME/VERSION.json`` after the
same validation. When the package has a ``requirements.lock`` at that commit,
the record names it with its SHA-256 as ``lock``. ``publish-core`` reads the version, licence and Python
requirement from ``pyproject.toml`` of the agent core at the ``https`` ADDRESS
and writes ``core/VERSION.json``, with ``lock`` in the same way.

Only the Python standard library and git are needed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
CORE = ROOT / "core"
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
VERSION = re.compile(r"[0-9]+(\.[0-9]+){0,3}")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
LICENSE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*( (WITH|AND|OR) [A-Za-z0-9][A-Za-z0-9.+-]*)*")
HUGGINGFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
RECORD_KEYS = {"elisa-package", "name", "version", "summary", "code", "requires",
               "contributes", "blobs", "lock"}
BLOB_KEYS = {"name", "sha256", "bytes", "sources", "license", "attribution", "optional"}
CORE_KEYS = {"elisa-agent-core", "version", "code", "requires", "lock"}
# The hashed requirements file a package or core repository may keep at its root.
LOCK = "requirements.lock"
PYTHON = re.compile(r">=[0-9]+(\.[0-9]+){0,2}")


def text(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def source_problem(source: Any) -> str | None:
    if not isinstance(source, dict):
        return "a source is not an object"
    if set(source) <= {"url", "doi"} and isinstance(source.get("url"), str):
        return None if source["url"].startswith("https://") else "a url source is not https"
    if (set(source) == {"huggingface", "revision", "file"} and text(source["huggingface"], HUGGINGFACE)
            and text(source["revision"], COMMIT) and text(source["file"], FILE)):
        return None
    return "a source is neither {url, doi} nor {huggingface, revision (40 hex), file}"


def code_problems(code: Any) -> list[str]:
    """Every reason a record's ``code`` may not be published."""
    if not isinstance(code, dict) or set(code) != {"git", "commit", "license"}:
        return ["code must have exactly git, commit and license"]
    found = []
    if not isinstance(code["git"], str) or not code["git"].startswith("https://"):
        found.append("code.git must be an https address")
    if not text(code["commit"], COMMIT):
        found.append("code.commit must be 40 hexadecimal digits")
    if not text(code["license"], LICENSE):
        found.append("code.license must be an SPDX licence expression; "
                     "code without a licence may not be used by anyone else")
    return found


def lock_problems(record: dict[str, Any]) -> list[str]:
    """Every reason a record's ``lock``, when it has one, may not be published."""
    lock = record.get("lock")
    if "lock" not in record or (isinstance(lock, dict) and set(lock) == {"file", "sha256"}
                                and text(lock["file"], FILE) and text(lock["sha256"], DIGEST)):
        return []
    return ["lock must have exactly file, a relative path, and sha256 (64 hex)"]


def core_problems(record: Any) -> list[str]:
    """Every reason a core release record may not be published."""
    if not isinstance(record, dict) or record.get("elisa-agent-core") != 1:
        return ["not an elisa-agent-core record of version 1"]
    found = [f"unknown field {key}" for key in sorted(set(record) - CORE_KEYS)]
    if not text(record.get("version"), VERSION):
        found.append("version must be dotted numbers")
    found.extend(code_problems(record.get("code")))
    requires = record.get("requires")
    if (not isinstance(requires, dict) or set(requires) != {"python"}
            or not text(requires["python"], PYTHON)):
        found.append("requires must have exactly python, as >=VERSION")
    return [*found, *lock_problems(record)]


def problems(record: Any) -> list[str]:
    """Every reason a record may not be published."""
    if not isinstance(record, dict) or record.get("elisa-package") != 1:
        return ["not an elisa-package record of version 1"]
    found = [f"unknown field {key}" for key in sorted(set(record) - RECORD_KEYS)]
    if not text(record.get("name"), NAME):
        found.append("name must be 1 to 64 lowercase letters, digits, '.', '_' or '-'")
    if not text(record.get("version"), VERSION):
        found.append("version must be dotted numbers")
    if not isinstance(record.get("summary"), str) or not record["summary"].strip():
        found.append("summary is missing")
    found.extend(code_problems(record.get("code")))
    requires = record.get("requires")
    if (not isinstance(requires, dict) or not isinstance(requires.get("core"), str)
            or not requires["core"].startswith(">=") or not text(requires["core"][2:], VERSION)):
        found.append("requires.core must be >=VERSION")
    contributes = record.get("contributes")
    if (not isinstance(contributes, list) or not contributes
            or not all(isinstance(name, str) and name for name in contributes)):
        found.append("contributes must list at least one entry-point name")
    found.extend(lock_problems(record))
    blobs = record.get("blobs")
    if not isinstance(blobs, list):
        return [*found, "blobs must be a list"]
    names = [blob.get("name") for blob in blobs if isinstance(blob, dict)]
    if len(set(names)) != len(blobs):
        found.append("blobs must be objects with distinct names")
    for blob in blobs:
        if not isinstance(blob, dict):
            continue
        label = f"blob {blob.get('name')}"
        if set(blob) != BLOB_KEYS:
            found.append(f"{label} must have exactly {', '.join(sorted(BLOB_KEYS))}")
            continue
        if not text(blob["name"], FILE):
            found.append(f"{label}: name is malformed")
        if not text(blob["sha256"], DIGEST):
            found.append(f"{label}: sha256 must be 64 lowercase hexadecimal digits")
        if type(blob["bytes"]) is not int or blob["bytes"] <= 0:
            found.append(f"{label}: bytes must be a positive whole number")
        if not isinstance(blob["optional"], bool):
            found.append(f"{label}: optional must be true or false")
        if not isinstance(blob["sources"], list):
            found.append(f"{label}: sources must be a list")
            continue
        found.extend(f"{label}: {problem}" for source in blob["sources"]
                     if (problem := source_problem(source)))
        if blob["optional"] is False and not blob["sources"]:
            found.append(f"{label}: a required blob needs a source")
        if blob["sources"] and not text(blob["license"], LICENSE):
            found.append(f"{label}: a published blob needs an SPDX licence expression")
        if blob["sources"] and not (isinstance(blob["attribution"], str) and blob["attribution"]):
            found.append(f"{label}: a published blob needs an attribution")
    return found


def git(*arguments: str, cwd: Path = ROOT) -> str:
    done = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(arguments)} failed: {done.stderr.strip()}")
    return done.stdout


def record_failures(path: Path) -> list[str]:
    """Why the file at ``path`` under ``packages/`` or ``core/`` may not stay."""
    place = path.relative_to(ROOT)
    core = CORE in path.parents
    depth = len(path.relative_to(CORE if core else PACKAGES).parts)
    if path.suffix != ".json" or depth != (1 if core else 2):
        where = "core/VERSION.json" if core else "packages/NAME/VERSION.json"
        return [f"{place}: only {where} belongs here"]
    try:
        record = json.loads(path.read_text())
    except ValueError as error:
        return [f"{place}: not JSON ({error})"]
    found = core_problems(record) if core else problems(record)
    if not found and core and record["version"] != path.stem:
        found.append("its version does not match its path")
    if not found and not core and (record["name"], record["version"]) != (path.parent.name,
                                                                           path.stem):
        found.append("its name and version do not match its path")
    return [f"{place}: {problem}" for problem in found]


def check(base: str | None) -> int:
    records = [path for directory in (PACKAGES, CORE) for path in sorted(directory.glob("**/*"))
               if not path.is_dir() and path.name != ".gitkeep"]
    failures = [failure for path in records for failure in record_failures(path)]
    if base is not None:
        changed = git("diff", "--name-status", "--no-renames", base, "--", "packages",
                      "core").splitlines()
        failures.extend(f"{line.split(maxsplit=1)[1]}: a published version may not be changed "
                        "or removed; publish a new version" for line in changed
                        if not line.startswith("A"))
    for failure in failures:
        print(failure, file=sys.stderr)
    print(f"{'FAILED' if failures else 'ok'}: {len(records)} records")
    return 1 if failures else 0


def refused(found: list[str], origin: str) -> int:
    for problem in found:
        print(f"{origin}: {problem}", file=sys.stderr)
    return 1


def write_record(path: Path, record: dict[str, Any], head: str) -> int:
    """Write a validated record, unless its version is already published."""
    if path.exists():
        print(f"{path.relative_to(ROOT)} is already published; publish a new version",
              file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {path.relative_to(ROOT)} at {head}")
    return 0


def read_at(repository: str, commit: str | None, name: str,
            optional: str | None = None) -> tuple[str, str, bytes | None]:
    """The commit a clone of ``repository`` is at, the text of its file ``name``,
    and the bytes of its regular file ``optional`` when it has one."""
    with tempfile.TemporaryDirectory() as scratch:
        clone = Path(scratch) / "clone"
        git("clone", "--quiet", repository, str(clone))
        if commit is not None:
            git("checkout", "--quiet", commit, cwd=clone)
        extra = clone / optional if optional is not None else None
        present = extra is not None and extra.is_file() and not extra.is_symlink()
        return (git("rev-parse", "HEAD", cwd=clone).strip(), (clone / name).read_text(),
                extra.read_bytes() if extra is not None and present else None)


def publish(repository: str, commit: str | None) -> int:
    head, described, lock = read_at(repository, commit, "elisa-package.json", LOCK)
    record = json.loads(described)
    if isinstance(record, dict) and isinstance(record.get("code"), dict):
        record["code"]["commit"] = head
    if isinstance(record, dict):
        record.pop("lock", None)
    if isinstance(record, dict) and lock is not None:
        record["lock"] = {"file": LOCK, "sha256": hashlib.sha256(lock).hexdigest()}
    found = problems(record)
    if found:
        return refused(found, repository)
    return write_record(PACKAGES / record["name"] / f"{record['version']}.json", record, head)


def project_field(project: str, name: str) -> str | None:
    """The string value of ``name`` in the ``[project]`` table of a pyproject file."""
    table = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", project, re.MULTILINE | re.DOTALL)
    found = table and re.search(rf'^{re.escape(name)}\s*=\s*"([^"]*)"\s*$', table.group(1),
                                re.MULTILINE)
    return found.group(1) if found else None


def publish_core(address: str, commit: str | None) -> int:
    head, project, lock = read_at(address, commit, "pyproject.toml", LOCK)
    record: dict[str, Any] = {"elisa-agent-core": 1, "version": project_field(project, "version"),
              "code": {"git": address, "commit": head,
                       "license": project_field(project, "license")},
              "requires": {"python": project_field(project, "requires-python")}}
    if lock is not None:
        record["lock"] = {"file": LOCK, "sha256": hashlib.sha256(lock).hexdigest()}
    found = core_problems(record)
    if found:
        return refused(found, address)
    return write_record(CORE / f"{record['version']}.json", record, head)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    checking = commands.add_parser("check")
    checking.add_argument("--base")
    publishing = commands.add_parser("publish")
    publishing.add_argument("repository")
    publishing.add_argument("commit", nargs="?")
    core = commands.add_parser("publish-core")
    core.add_argument("address")
    core.add_argument("commit", nargs="?")
    arguments = parser.parse_args()
    if arguments.command == "check":
        return check(arguments.base)
    if arguments.command == "publish-core":
        return publish_core(arguments.address, arguments.commit)
    return publish(arguments.repository, arguments.commit)


if __name__ == "__main__":
    raise SystemExit(main())
