#!/usr/bin/env python3
"""Preview a release, or create its branch/tag and advance master with --apply."""

import sys

# A preview must not even create local __pycache__ files when importing helpers.
sys.dont_write_bytecode = True

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlencode, urlparse

# Reuse the helpers that also run as standalone commands in GitHub Actions.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from config import MAIN_BRANCH, REPO_ROOT
from release_notes import candidate_files


class ReleaseError(Exception):
    """A prerequisite or release operation failed; it is safe to report to the user."""


def command(*args: str, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
    if check and result.returncode:
        raise ReleaseError(f"{' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result


def version_tuple(version: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ReleaseError(f"Invalid version '{version}'; supply bare X.Y.Z (no v prefix or suffix).")
    return tuple(int(part) for part in version.split("."))


def github_repository(remote: str) -> tuple[str, str]:
    """Resolve an HTTPS/SSH origin explicitly, without relying on GH_REPO."""
    if "://" not in remote:
        match = re.fullmatch(r"(?:[^@]+@)?([^:]+):(.+)", remote)
        if not match:
            raise ReleaseError("origin must be a GitHub HTTPS or SSH repository URL.")
        host, path = match.groups()
    else:
        parsed = urlparse(remote)
        host, path = parsed.hostname, parsed.path
    path = path.strip("/").removesuffix(".git")
    if not host or not re.fullmatch(r"[\w.-]+/[\w.-]+", path):
        raise ReleaseError("Cannot determine the GitHub host and owner/repository from origin.")
    return host.lower(), path


class GitHub:
    def __init__(self, remote: str, root: Path):
        self.host, self.repository = github_repository(remote)
        self.root = root
        command("gh", "auth", "status", "--hostname", self.host, cwd=root)

    def api(self, endpoint: str, *, paginate: bool = False, missing_ok: bool = False):
        args = ["gh", "api", "--hostname", self.host, "--method", "GET", f"repos/{self.repository}/{endpoint}"]
        if paginate:
            args.extend(["--paginate", "--slurp"])
        result = command(*args, cwd=self.root, check=False)
        if result.returncode:
            if missing_ok and "HTTP 404" in result.stderr:
                return None
            raise ReleaseError(f"GitHub API request failed: {result.stderr.strip() or result.stdout.strip()}")
        return json.loads(result.stdout)

    def file(self, sha: str, path: str) -> str | None:
        data = self.api(f"contents/{path}?ref={sha}", missing_ok=True)
        if data is None:
            return None
        if not isinstance(data, dict) or data.get("encoding") != "base64":
            raise ReleaseError(f"Cannot read committed file {path} at {sha} from GitHub.")
        return base64.b64decode(data["content"]).decode("utf-8")

    def runs(self, branch: str, sha: str) -> list[dict]:
        query = urlencode(dict(branch=branch, head_sha=sha, event="push", per_page=100))
        pages = self.api(f"actions/runs?{query}", paginate=True)
        return [run for page in pages for run in page["workflow_runs"]]


def ci_problems(runs: list[dict], branch: str, sha: str) -> list[str]:
    """Only the latest run/attempt of each workflow for this branch/SHA counts."""
    def order(item):
        return item["run_number"], item.get("run_attempt", 1), item["id"]

    latest = {}
    for run in runs:
        if run["head_sha"] != sha or run["head_branch"] != branch or run["event"] != "push":
            continue
        key = run["workflow_id"]
        if key not in latest or order(run) > order(latest[key]):
            latest[key] = run
    if not latest:
        return [f"No push pipeline results found for {branch} at {sha}."]
    problems = []
    for run in latest.values():
        state = run["conclusion"] if run["status"] == "completed" else run["status"]
        print(f"CI: {run['name']}: {state} — {run['html_url']}")
        if run["status"] != "completed" or run["conclusion"] != "success":
            problems.append(f"{run['name']}: {state} — {run['html_url']}")
    return problems


def next_snapshot(content: str, version: str) -> tuple[str | None, str]:
    """Return the updated properties and target version, never downgrading master."""
    matches = list(re.finditer(r"(?m)^version=([^\r\n]+)", content))
    if len(matches) != 1 or not matches[0][1].endswith("-SNAPSHOT"):
        raise ReleaseError("master's gradle.properties must contain one version=X.Y.Z-SNAPSHOT line.")
    current = version_tuple(matches[0][1].removesuffix("-SNAPSHOT"))
    major, minor, _ = version_tuple(version)
    target = (major, minor + 1, 0)
    snapshot = f"{major}.{minor + 1}.0-SNAPSHOT"
    if current >= target:
        return None, matches[0][1]
    start, end = matches[0].span(1)
    return content[:start] + snapshot + content[end:], snapshot


@dataclass(frozen=True)
class Plan:
    version: str
    branch: str
    sha: str
    master: str
    refs: dict[str, str]
    tag: str
    already_tagged: bool
    notes: str
    snapshot: str | None

    @property
    def branch_exists(self) -> bool:
        return f"refs/heads/{self.branch}" in self.refs


class Release:
    def __init__(self, root: Path = REPO_ROOT, github: GitHub | None = None):
        self.root = root
        self.github = github

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        # Disable fsmonitor as well as optional index locks for read-only previews.
        return command("git", "-c", "core.fsmonitor=false", *args, cwd=cwd or self.root, check=check).stdout.strip()

    def refs(self, version: str, branch: str) -> dict[str, str]:
        output = self.git("ls-remote", "origin", f"refs/heads/{MAIN_BRANCH}",
                          f"refs/heads/{branch}", f"refs/tags/v{version}*")
        return {ref: sha for sha, ref in (line.split() for line in output.splitlines())}

    def checkout(self, expected: str | None = None) -> str:
        if self.git("rev-parse", "--abbrev-ref", "HEAD") != MAIN_BRANCH:
            raise ReleaseError("Run this script from a checkout of master.")
        if self.git("status", "--porcelain", "--untracked-files=all"):
            raise ReleaseError("Working tree is not clean; commit or remove pending changes before releasing.")
        head = self.git("rev-parse", "HEAD")
        if expected is not None and head != expected:
            raise ReleaseError("Local master must exactly match origin/master; synchronize it and rerun.")
        return head

    def prepare(self, version: str, rc: bool) -> Plan:
        major, minor, _ = version_tuple(version)
        branch = f"{major}.{minor}"
        self.checkout()
        remote = self.git("remote", "get-url", "origin")
        push_urls = self.git("remote", "get-url", "--push", "--all", "origin").splitlines()
        if push_urls != [remote]:
            if len(push_urls) != 1 or github_repository(push_urls[0]) != github_repository(remote):
                raise ReleaseError("origin must fetch and push to the same single repository.")
        refs = self.refs(version, branch)
        master = refs.get(f"refs/heads/{MAIN_BRANCH}")
        if not master:
            raise ReleaseError("origin/master does not exist.")
        self.checkout(master)
        if self.github is None:
            self.github = GitHub(remote, self.root)
        sha = refs.get(f"refs/heads/{branch}", master)

        def tagged_commit(tag: str) -> str | None:
            ref = f"refs/tags/{tag}"
            return refs.get(ref + "^{}", refs.get(ref))

        tag = f"v{version}"
        if rc:
            if tagged_commit(tag):
                raise ReleaseError(f"Stable tag {tag} already exists; cannot create another RC for that version.")
            pattern = re.compile(rf"refs/tags/v{re.escape(version)}-RC([0-9]+)$")
            numbers = [int(match[1]) for ref in refs if (match := pattern.fullmatch(ref))]
            number = max(numbers, default=0)
            if number == 0 or tagged_commit(f"{tag}-RC{number}") != sha:
                number += 1
            tag = f"{tag}-RC{number}"
        existing = tagged_commit(tag)
        if existing and existing != sha:
            raise ReleaseError(f"Tag {tag} already points to {existing}, not release commit {sha}; refusing to overwrite it.")
        if not existing:
            self.local_tag(tag, sha)

        notes = None
        for candidate in candidate_files(version):
            path = candidate.relative_to(REPO_ROOT).as_posix()
            content = self.github.file(sha, path)
            if content is not None:
                if not content.strip():
                    raise ReleaseError(f"Release notes {path} are empty at {branch} ({sha}).")
                notes = path
                break
        if notes is None:
            raise ReleaseError(f"No committed release notes for {version} at {branch} ({sha}).")
        snapshot = None
        if not rc:
            content = self.github.file(master, "gradle.properties")
            if content is None:
                raise ReleaseError("gradle.properties is missing from origin/master.")
            updated, target = next_snapshot(content, version)
            snapshot = target if updated is not None else None
        return Plan(version, branch, sha, master, refs, tag, bool(existing), notes, snapshot)

    def unchanged(self, plan: Plan) -> None:
        self.checkout(plan.master)
        if self.refs(plan.version, plan.branch) != plan.refs:
            raise ReleaseError("Remote branches or release tags changed during inspection; rerun to inspect the new state.")

    def local_tag(self, tag: str, sha: str) -> bool:
        ref = f"refs/tags/{tag}"
        exists = bool(self.git("show-ref", "--verify", ref, check=False))
        if exists and (self.git("rev-parse", f"{ref}^{{commit}}") != sha
                       or self.git("cat-file", "-t", ref) != "tag"):
            raise ReleaseError(f"Local tag {tag} conflicts with the planned annotated tag; resolve it and rerun.")
        return exists

    @contextmanager
    def worktree(self, sha: str):
        with tempfile.TemporaryDirectory(prefix="lh-release-") as directory:
            path = Path(directory) / "worktree"
            self.git("worktree", "add", "--detach", str(path), sha)
            try:
                yield path
            finally:
                self.git("worktree", "remove", "--force", str(path))

    def publish_tag(self, plan: Plan) -> None:
        self.git("fetch", "--no-tags", "origin", f"refs/heads/{plan.branch}")
        self.unchanged(plan)
        ref = f"refs/tags/{plan.tag}"
        local = self.local_tag(plan.tag, plan.sha)
        with self.worktree(plan.sha) as path:
            if not local:
                self.git("-c", "tag.gpgSign=false", "tag", "-a", plan.tag, plan.sha,
                         "-m", f"Release {plan.tag.removeprefix('v')}", cwd=path)
            self.git("push", "--no-follow-tags", "origin", f"{ref}:{ref}", cwd=path)
        print(f"Pushed {plan.tag}; the existing release workflow will publish it.")

    def bump_master(self, plan: Plan) -> None:
        self.checkout(plan.master)
        self.git("fetch", "--no-tags", "origin", f"refs/heads/{MAIN_BRANCH}")
        master = self.git("rev-parse", "FETCH_HEAD")
        # Ensure the original checkout can be fast-forwarded before pushing anything.
        command("git", "merge-base", "--is-ancestor", plan.master, master, cwd=self.root)
        with self.worktree(master) as path:
            properties = path / "gradle.properties"
            content = properties.read_bytes().decode("utf-8")
            updated, snapshot = next_snapshot(content, plan.version)
            if updated is not None:
                properties.write_bytes(updated.encode("utf-8"))
                self.git("add", "--", "gradle.properties", cwd=path)
                self.git("-c", "commit.gpgSign=false", "commit", "-m", f"chore: bump version to {snapshot}", cwd=path)
                self.git("push", "--no-follow-tags", "origin", f"HEAD:refs/heads/{MAIN_BRANCH}", cwd=path)
                print(f"Pushed master version bump to {snapshot}.")
            else:
                print(f"Master is already at {snapshot}; no version bump needed.")
        self.checkout(plan.master)
        self.git("fetch", "--no-tags", "origin", f"refs/heads/{MAIN_BRANCH}")
        self.git("merge", "--ff-only", "--no-edit", "FETCH_HEAD")
        print("Local master is synchronized with origin/master.")

    def run(self, version: str, *, rc: bool = False, apply: bool = False) -> None:
        plan = self.prepare(version, rc)
        print("APPLY" if apply else "PREVIEW — read-only; supply --apply to execute")
        print(f"Branch: origin/{plan.branch} at {plan.sha}"
              + ("" if plan.branch_exists else " (will be created from origin/master)"))
        print(f"Notes: {plan.notes} (committed and nonempty)")
        print(f"Annotated tag: {plan.tag}" + (" (already released)" if plan.already_tagged else " (will be pushed)"))
        if not rc:
            print(f"Master: bump gradle.properties to {plan.snapshot} after tag push"
                  if plan.snapshot else "Master: version already at or beyond the next minor snapshot")
        problems = []
        if plan.already_tagged:
            print("CI: reusing an already-pushed tag; no new pre-tag checks needed.")
        else:
            problems = ci_problems(self.github.runs(plan.branch, plan.sha), plan.branch, plan.sha)
        if not plan.branch_exists:
            if apply:
                self.git("fetch", "--no-tags", "origin", f"refs/heads/{MAIN_BRANCH}")
                self.unchanged(plan)
                with self.worktree(plan.sha) as path:
                    # An empty expected ref prevents overwriting a concurrently created branch.
                    self.git("push", "--no-follow-tags", f"--force-with-lease=refs/heads/{plan.branch}:",
                             "origin", f"HEAD:refs/heads/{plan.branch}", cwd=path)
                print(f"Created and pushed origin/{plan.branch}.")
            raise ReleaseError(f"{'Created' if apply else 'Would create'} origin/{plan.branch}; "
                               "wait for its push pipelines to finish, then rerun. No release tag was pushed.")
        if problems:
            raise ReleaseError("CI is not green:\n  " + "\n  ".join(problems)
                               + "\nWait for successful pipelines and rerun; no tag was pushed.")
        if not apply:
            print("Preview complete; no local or remote changes made.")
            return
        self.unchanged(plan)
        if not plan.already_tagged:
            self.publish_tag(plan)
        if not rc:
            try:
                self.bump_master(plan)
            except (ReleaseError, OSError) as error:
                raise ReleaseError(f"Tag {plan.tag} is on origin, but the master update is incomplete: {error}\n"
                                   "Synchronize local master if needed, then rerun with --apply; the tag will be reused.") from error
        print(f"Release {plan.tag} complete.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="Bare release version, e.g. 1.4.0")
    parser.add_argument("--next-rc", action="store_true", help="Release the next RC instead of a stable version")
    parser.add_argument("--apply", action="store_true", help="Execute the release (default: read-only preview)")
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 10):
            raise ReleaseError("Python 3.10 or newer is required.")
        for executable in ("git", "gh"):
            if shutil.which(executable) is None:
                raise ReleaseError(f"Required executable '{executable}' was not found on PATH.")
        Release().run(args.version, rc=args.next_rc, apply=args.apply)
    except (ReleaseError, OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
