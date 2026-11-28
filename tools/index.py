#!/usr/bin/env python3
"""Check the index, and publish package versions into it.

    python3 tools/index.py check [--base REF]
    python3 tools/index.py publish REPOSITORY [COMMIT]

``check`` validates every record under ``packages/``. With ``--base`` it also
refuses any change to a record that exists at REF: published versions are
immutable. ``publish`` reads ``elisa-package.json`` from a package repository
at COMMIT (default: the head of its default branch), adds the commit, and
writes ``packages/NAME/VERSION.json`` after the same validation.

Only the Python standard library and git are needed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
VERSION = re.compile(r"[0-9]+(\.[0-9]+){0,3}")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
LICENSE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*( (WITH|AND|OR) [A-Za-z0-9][A-Za-z0-9.+-]*)*")
HUGGINGFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
RECORD_KEYS = {"elisa-package", "name", "version", "summary", "code", "requires",
               "contributes", "blobs"}
BLOB_KEYS = {"name", "sha256", "bytes", "sources", "license", "attribution", "optional"}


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
    code = record.get("code")
    if not isinstance(code, dict) or set(code) != {"git", "commit", "license"}:
        found.append("code must have exactly git, commit and license")
    else:
        if not isinstance(code["git"], str) or not code["git"].startswith("https://"):
            found.append("code.git must be an https address")
        if not text(code["commit"], COMMIT):
            found.append("code.commit must be 40 hexadecimal digits")
        if not text(code["license"], LICENSE):
            found.append("code.license must be an SPDX licence expression; "
                         "code without a licence may not be used by anyone else")
    requires = record.get("requires")
    if (not isinstance(requires, dict) or not isinstance(requires.get("core"), str)
            or not requires["core"].startswith(">=") or not text(requires["core"][2:], VERSION)):
        found.append("requires.core must be >=VERSION")
    contributes = record.get("contributes")
    if (not isinstance(contributes, list) or not contributes
            or not all(isinstance(name, str) and name for name in contributes)):
        found.append("contributes must list at least one entry-point name")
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


def check(base: str | None) -> int:
    failures = []
    for path in sorted(PACKAGES.glob("**/*")):
        if path.is_dir() or path.name == ".gitkeep":
            continue
        place = path.relative_to(ROOT)
        if path.suffix != ".json" or len(path.relative_to(PACKAGES).parts) != 2:
            failures.append(f"{place}: only packages/NAME/VERSION.json belongs here")
            continue
        try:
            record = json.loads(path.read_text())
        except ValueError as error:
            failures.append(f"{place}: not JSON ({error})")
            continue
        found = problems(record)
        if not found and (record["name"], record["version"]) != (path.parent.name, path.stem):
            found.append("its name and version do not match its path")
        failures.extend(f"{place}: {problem}" for problem in found)
    if base is not None:
        changed = git("diff", "--name-status", "--no-renames", base, "--", "packages").splitlines()
        failures.extend(f"{line.split(maxsplit=1)[1]}: a published version may not be changed "
                        "or removed; publish a new version" for line in changed
                        if not line.startswith("A"))
    for failure in failures:
        print(failure, file=sys.stderr)
    print(f"{'FAILED' if failures else 'ok'}: {len(list(PACKAGES.glob('*/*.json')))} records")
    return 1 if failures else 0


def publish(repository: str, commit: str | None) -> int:
    with tempfile.TemporaryDirectory() as scratch:
        clone = Path(scratch) / "package"
        git("clone", "--quiet", repository, str(clone))
        if commit is not None:
            git("checkout", "--quiet", commit, cwd=clone)
        head = git("rev-parse", "HEAD", cwd=clone).strip()
        record = json.loads((clone / "elisa-package.json").read_text())
    if isinstance(record, dict) and isinstance(record.get("code"), dict):
        record["code"]["commit"] = head
    found = problems(record)
    if found:
        for problem in found:
            print(f"{repository}: {problem}", file=sys.stderr)
        return 1
    path = PACKAGES / record["name"] / f"{record['version']}.json"
    if path.exists():
        print(f"{path.relative_to(ROOT)} is already published; publish a new version",
              file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {path.relative_to(ROOT)} at {head}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    checking = commands.add_parser("check")
    checking.add_argument("--base")
    publishing = commands.add_parser("publish")
    publishing.add_argument("repository")
    publishing.add_argument("commit", nargs="?")
    arguments = parser.parse_args()
    if arguments.command == "check":
        return check(arguments.base)
    return publish(arguments.repository, arguments.commit)


if __name__ == "__main__":
    raise SystemExit(main())
