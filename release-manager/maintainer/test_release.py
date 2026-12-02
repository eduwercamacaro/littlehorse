"""Exercise release flows with mocked Git CLI calls and GitHub responses."""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import dataclass
from fnmatch import fnmatchcase
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

# Make the maintainer package importable when discovery starts in this directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from maintainer import release


@dataclass(frozen=True)
class FakeTag:
    commit: str
    message: str | None
    object_id: str


class FakeGitCLI:
    """Stateful subprocess responses for the Git commands used by the release flow.

    This is deliberately a test double, not a Git implementation. Unexpected
    commands fail instead of falling back to executing an external program.
    """

    def __init__(self, root):
        self.root = root
        self.commits = {}
        self.branch = "master"
        self.dirty = ""
        self.local_tags = {}
        self.remote_tags = {}
        self.remote_branches = {}
        self.worktrees = {}
        self.pushes = []
        self.fail_master_push = False
        self.before_push = None
        self.counter = 0
        self.head = self.fetch_head = self.commit({
            "release_notes/1.4.md": b"Release notes\n",
            "gradle.properties": b"version=1.4.0-SNAPSHOT\r\ngroup=io.littlehorse\r\n",
        })
        self.remote_branches.update(master=self.head, **{"1.4": self.head})
        self.write_checkout(root, self.head)

    def object_id(self):
        self.counter += 1
        return f"{self.counter:040x}"

    def commit(self, files):
        sha = self.object_id()
        self.commits[sha] = dict(files)
        return sha

    def tag(self, name, sha, message="Release"):
        tag = FakeTag(sha, message, self.object_id() if message is not None else sha)
        self.local_tags[name] = tag
        return tag

    def write_checkout(self, path, sha):
        for name, content in self.commits[sha].items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    def run(self, argv, *, cwd, **kwargs):
        if argv[0] != "git":
            raise AssertionError(f"Unexpected CLI executable: {argv[0]}")
        args = list(argv[1:])
        while args[:1] == ["-c"]:
            args = args[2:]
        cwd = Path(cwd)

        def result(stdout="", returncode=0, stderr=""):
            return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

        if args == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return result(self.branch)
        if args[0] == "status":
            return result(self.dirty)
        if args[0:2] == ["remote", "get-url"]:
            return result("https://github.com/example/release.git")
        if args[0] == "ls-remote":
            refs = {f"refs/heads/{name}": sha for name, sha in self.remote_branches.items()}
            for name, tag in self.remote_tags.items():
                refs[f"refs/tags/{name}"] = tag.object_id
                if tag.message is not None:
                    refs[f"refs/tags/{name}^{{}}"] = tag.commit
            return result("\n".join(f"{sha}\t{ref}" for ref, sha in sorted(refs.items())
                                    if any(fnmatchcase(ref, pattern) for pattern in args[2:])))
        if args[:2] == ["show-ref", "--verify"]:
            tag = self.local_tags.get(args[-1].removeprefix("refs/tags/"))
            return result(f"{tag.object_id} {args[-1]}" if tag else "", 0 if tag else 1)
        if args[0] == "rev-parse":
            ref = args[-1]
            if ref == "HEAD":
                return result(self.worktrees.get(cwd, self.head))
            if ref == "FETCH_HEAD":
                return result(self.fetch_head)
            if ref.endswith("^{commit}"):
                return result(self.local_tags[ref.removeprefix("refs/tags/").removesuffix("^{commit}")].commit)
        if args[:2] == ["cat-file", "-t"]:
            tag = self.local_tags[args[-1].removeprefix("refs/tags/")]
            return result("tag" if tag.message is not None else "commit")
        if args[0] == "fetch":
            self.fetch_head = self.remote_branches[args[-1].removeprefix("refs/heads/")]
            return result()
        if args[:2] == ["worktree", "add"]:
            path, sha = Path(args[-2]), args[-1]
            self.write_checkout(path, sha)
            self.worktrees[path] = sha
            return result()
        if args[:2] == ["worktree", "remove"]:
            path = Path(args[-1])
            del self.worktrees[path]
            shutil.rmtree(path)
            return result()
        if args[0] == "tag" and args[1] == "-a":
            self.tag(args[2], args[3], args[args.index("-m") + 1])
            return result()
        if args[0] == "push":
            if self.before_push:
                self.before_push()
            source, destination = args[-1].split(":")
            if destination.startswith("refs/tags/"):
                name = source.removeprefix("refs/tags/")
                self.remote_tags[name] = self.local_tags[name]
                sha = self.remote_tags[name].commit
            else:
                branch = destination.removeprefix("refs/heads/")
                sha = self.worktrees[cwd]
                lease = f"--force-with-lease={destination}:"
                if lease in args and branch in self.remote_branches and self.remote_branches[branch] != sha:
                    return result(returncode=1, stderr="stale branch lease")
                if branch == "master" and self.fail_master_push:
                    return result(returncode=1, stderr="push denied")
                self.remote_branches[branch] = sha
            self.pushes.append((destination, sha))
            return result()
        if args[0] in ("add", "merge-base"):
            return result()
        if args[0] == "commit":
            files = {str(path.relative_to(cwd)): path.read_bytes() for path in cwd.rglob("*") if path.is_file()}
            self.worktrees[cwd] = self.commit(files)
            return result()
        if args[0] == "merge":
            self.head = self.fetch_head
            self.write_checkout(self.root, self.head)
            return result()
        raise AssertionError(f"Unexpected mocked Git command: {args}")


class FakeGitHub:
    """Read committed file fixtures and supply API-shaped CI results in memory."""

    def __init__(self, commits):
        self.commits = commits
        self.results = None
        self.on_runs = None

    def file(self, sha, path):
        content = self.commits[sha].get(path)
        return content.decode("utf-8") if content is not None else None

    def runs(self, branch, sha):
        if self.on_runs:
            self.on_runs()
        return [self.run(branch, sha)] if self.results is None else self.results

    @staticmethod
    def run(branch, sha, *, workflow=1, number=1, attempt=1, status="completed", conclusion="success"):
        return dict(id=number, workflow_id=workflow, run_number=number, run_attempt=attempt,
                    name=f"workflow-{workflow}", head_branch=branch, head_sha=sha, event="push",
                    status=status, conclusion=conclusion, html_url=f"https://example.test/runs/{number}")


class ReleaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        # Fail closed if any test or release code bypasses the mocked CLI boundary.
        blocker = patch.object(subprocess, "Popen", side_effect=AssertionError("External processes are disabled in release tests"))
        self.processes = blocker.start()
        self.addCleanup(blocker.stop)
        self.addCleanup(self.processes.assert_not_called)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git = FakeGitCLI(self.root)
        cli = patch.object(release.subprocess, "run", side_effect=self.git.run)
        self.cli = cli.start()
        self.addCleanup(cli.stop)
        self.initial = self.git.head
        self.github = FakeGitHub(self.git.commits)
        self.manager = release.Release(self.root, self.github)
        self.output = io.StringIO()
        redirect = redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def publish_change(self, files, *, release_branch=False):
        content = dict(self.git.commits[self.git.head], **files)
        self.git.head = self.git.commit(content)
        self.git.remote_branches["master"] = self.git.head
        if release_branch:
            self.git.remote_branches["1.4"] = self.git.head
        self.git.write_checkout(self.root, self.git.head)
        return self.git.head

    def tag(self, name, sha=None):
        self.git.remote_tags[name] = self.git.tag(name, sha or self.initial)

    def snapshot(self):
        files = {str(path): (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in self.root.rglob("*") if path.is_file()}
        state = deepcopy((self.git.head, self.git.fetch_head, self.git.remote_branches,
                          self.git.local_tags, self.git.remote_tags, self.git.commits, self.git.pushes))
        return files, state

    def assert_master_unchanged(self):
        self.assertEqual(self.git.head, self.initial)
        self.assertEqual(self.git.remote_branches["master"], self.initial)

    def test_default_preview_changes_no_files_or_git_state(self):
        # Preview may inspect state, but must not alter files or request any Git mutation.
        before = self.snapshot()
        self.manager.run("1.4.0")
        self.assertEqual(self.snapshot(), before)
        self.assertIn("PREVIEW", self.output.getvalue())
        self.assertIn("1.5.0-SNAPSHOT", self.output.getvalue())
        commands = [call.args[0] for call in self.cli.call_args_list]
        for mutation in ("fetch", "worktree", "tag", "push", "commit", "merge"):
            self.assertFalse(any(mutation in command for command in commands), mutation)

    def test_missing_branch_preview_is_read_only_and_reports_next_step(self):
        # Preview reports the need to create a branch without actually creating it.
        del self.git.remote_branches["1.4"]
        before = self.snapshot()
        with self.assertRaisesRegex(release.ReleaseError, "Would create origin/1.4"):
            self.manager.run("1.4.0", rc=True)
        self.assertEqual(self.snapshot(), before)

    def test_apply_stable_tags_release_commit_then_bumps_only_master(self):
        # Publish the tested commit first, then bump only master's version and clean up worktrees.
        self.manager.run("1.4.0", apply=True)
        tag = self.git.remote_tags["v1.4.0"]
        self.assertEqual(tag.commit, self.initial)
        self.assertEqual(tag.message, "Release 1.4.0")
        self.assertEqual(self.git.remote_branches["1.4"], self.initial)
        original = self.git.commits[self.initial]
        updated = self.git.commits[self.git.head]
        self.assertEqual([name for name in updated if original[name] != updated[name]], ["gradle.properties"])
        self.assertEqual((self.root / "gradle.properties").read_bytes(),
                         b"version=1.5.0-SNAPSHOT\r\ngroup=io.littlehorse\r\n")
        self.assertEqual(self.git.head, self.git.remote_branches["master"])
        self.assertEqual(self.git.branch, "master")
        self.assertEqual(self.git.worktrees, {})
        self.assertEqual([ref for ref, sha in self.git.pushes], ["refs/tags/v1.4.0", "refs/heads/master"])

    def test_apply_rc_does_not_bump_master(self):
        # Publishing an RC must leave the development snapshot on master unchanged.
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(list(self.git.remote_tags), ["v1.4.0-RC1"])
        self.assert_master_unchanged()

    def test_next_rc_uses_numeric_highest_number_for_exact_base(self):
        # Changed code advances RC9 to RC10; another base version's RCs do not affect numbering.
        for tag in ("v1.4.0-RC2", "v1.4.0-RC9", "v1.4.1-RC50"):
            self.tag(tag)
        self.publish_change({"change.txt": b"new candidate"}, release_branch=True)
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertIn("v1.4.0-RC10", self.git.remote_tags)

    def test_same_commit_rc_rerun_reuses_tag(self):
        # Retrying an unchanged candidate must not create another tag or push it again.
        self.manager.run("1.4.0", rc=True, apply=True)
        before = self.git.remote_tags["v1.4.0-RC1"]
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(list(self.git.remote_tags), ["v1.4.0-RC1"])
        self.assertEqual(self.git.remote_tags["v1.4.0-RC1"], before)
        self.assertEqual(len(self.git.pushes), 1)

    def test_stable_rerun_does_not_bump_again(self):
        # Retrying a completed stable release must not add another version commit or push.
        self.manager.run("1.4.0", apply=True)
        head = self.git.head
        self.manager.run("1.4.0", apply=True)
        self.assertEqual(self.git.head, head)
        self.assertEqual(len(self.git.pushes), 2)

    def test_tag_pushed_but_bump_failed_can_resume(self):
        # A failed master push keeps the published tag; retry finishes the bump without new CI.
        self.git.fail_master_push = True
        with self.assertRaisesRegex(release.ReleaseError, "master update is incomplete"):
            self.manager.run("1.4.0", apply=True)
        tag = self.git.remote_tags["v1.4.0"]
        self.assert_master_unchanged()
        self.assertEqual(self.git.worktrees, {})
        self.git.fail_master_push = False
        self.github.results = []
        self.manager.run("1.4.0", apply=True)
        self.assertEqual(self.git.remote_tags["v1.4.0"], tag)
        self.assertIn("1.5.0-SNAPSHOT", (self.root / "gradle.properties").read_text())

    def test_newer_master_is_not_downgraded(self):
        # Releasing an older version must not rewind master's newer development snapshot.
        head = self.publish_change({"gradle.properties": b"version=1.6.0-SNAPSHOT\n"})
        self.manager.run("1.4.0", apply=True)
        self.assertEqual(self.git.head, head)
        self.assertEqual(self.git.remote_tags["v1.4.0"].commit, self.initial)
        self.assertEqual([ref for ref, sha in self.git.pushes], ["refs/tags/v1.4.0"])

    def test_branch_creation_stops_and_next_invocation_can_release(self):
        # First apply prepares the missing branch and stops for CI; a later apply can tag it.
        del self.git.remote_branches["1.4"]
        with self.assertRaisesRegex(release.ReleaseError, "Created origin/1.4"):
            self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(self.git.remote_branches["1.4"], self.initial)
        self.assertEqual(self.git.remote_tags, {})
        self.assert_master_unchanged()
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(list(self.git.remote_tags), ["v1.4.0-RC1"])

    def test_not_green_ci_never_pushes_a_tag_or_bump(self):
        # Pending and unsuccessful pipeline results must all block release pushes.
        for status, conclusion in (("queued", None), ("in_progress", None), ("completed", "failure"),
                                   ("completed", "cancelled"), ("completed", "timed_out"), ("completed", "skipped")):
            with self.subTest(status=status, conclusion=conclusion):
                self.github.results = [self.github.run("1.4", self.initial, status=status, conclusion=conclusion)]
                with self.assertRaisesRegex(release.ReleaseError, "CI is not green"):
                    self.manager.run("1.4.0", apply=True)
                self.assertEqual(self.git.pushes, [])
                self.assert_master_unchanged()

    def test_missing_or_wrong_branch_or_wrong_sha_results_do_not_qualify(self):
        # CI must belong to both the exact release branch and commit; missing results also block.
        for results in ([], [self.github.run("master", self.initial)], [self.github.run("1.4", "0" * 40)]):
            with self.subTest(results=results):
                self.github.results = results
                with self.assertRaisesRegex(release.ReleaseError, "No push pipeline results"):
                    self.manager.run("1.4.0", apply=True)
                self.assertEqual(self.git.pushes, [])

    def test_all_workflows_must_pass_and_latest_rerun_wins(self):
        # A successful rerun clears one workflow's failure, but every other workflow must also pass.
        self.github.results = [
            self.github.run("1.4", self.initial, conclusion="failure"),
            self.github.run("1.4", self.initial, attempt=2),
            self.github.run("1.4", self.initial, workflow=2, status="in_progress", conclusion=None),
        ]
        with self.assertRaisesRegex(release.ReleaseError, "workflow-2: in_progress"):
            self.manager.run("1.4.0", rc=True, apply=True)
        self.github.results[-1] = self.github.run("1.4", self.initial, workflow=2)
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(list(self.git.remote_tags), ["v1.4.0-RC1"])

    def test_latest_pending_run_blocks_older_success(self):
        # An older green run must not mask a newer queued run of the same workflow.
        self.github.results = [self.github.run("1.4", self.initial),
                               self.github.run("1.4", self.initial, number=2, status="queued", conclusion=None)]
        with self.assertRaisesRegex(release.ReleaseError, "queued"):
            self.manager.run("1.4.0", apply=True)

    def test_notes_on_master_do_not_substitute_for_release_branch_notes(self):
        # Notes committed only on master cannot satisfy the release commit's notes requirement.
        self.publish_change({"release_notes/1.4.2.md": b"Patch notes"})
        with self.assertRaisesRegex(release.ReleaseError, "No committed release notes"):
            self.manager.run("1.4.2", apply=True)
        self.assertEqual(self.git.pushes, [])

    def test_empty_exact_notes_do_not_use_nonempty_fallback(self):
        # An existing but empty preferred notes file must fail instead of using the fallback.
        self.publish_change({"release_notes/1.4.0.md": b" \n\t"}, release_branch=True)
        with self.assertRaisesRegex(release.ReleaseError, "notes.*empty"):
            self.manager.run("1.4.0", apply=True)

    def test_dirty_or_wrong_checkout_is_rejected(self):
        # Both pending changes and a checkout outside master must fail startup validation.
        self.git.dirty = "?? untracked.txt"
        with self.assertRaisesRegex(release.ReleaseError, "not clean"):
            self.manager.run("1.4.0")
        self.git.dirty = ""
        self.git.branch = "other"
        with self.assertRaisesRegex(release.ReleaseError, "checkout of master"):
            self.manager.run("1.4.0")

    def test_master_ahead_or_behind_origin_is_rejected(self):
        # Startup accepts neither unpublished local commits nor unpulled remote commits.
        new = self.git.commit(self.git.commits[self.initial])
        self.git.head = new
        with self.assertRaisesRegex(release.ReleaseError, "exactly match origin/master"):
            self.manager.run("1.4.0")
        self.git.head = self.initial
        self.git.remote_branches["master"] = new
        with self.assertRaisesRegex(release.ReleaseError, "exactly match origin/master"):
            self.manager.run("1.4.0")

    def test_conflicting_remote_stable_tag_is_never_overwritten(self):
        # A stable version already assigned to another commit must remain untouched.
        self.tag("v1.4.0")
        self.publish_change({"new.txt": b"new"}, release_branch=True)
        before = self.snapshot()
        with self.assertRaisesRegex(release.ReleaseError, "refusing to overwrite"):
            self.manager.run("1.4.0", apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_conflicting_local_tag_is_reported_in_preview(self):
        # Even preview must detect a local lightweight tag that conflicts with the annotated tag.
        self.git.tag("v1.4.0", self.initial, message=None)
        with self.assertRaisesRegex(release.ReleaseError, "Local tag.*conflicts"):
            self.manager.run("1.4.0")

    def test_local_annotated_tag_from_interrupted_push_can_be_reused(self):
        # Retry can push an already-created local annotated tag without replacing its object.
        tag = self.git.tag("v1.4.0-RC1", self.initial, "Release 1.4.0-RC1")
        self.manager.run("1.4.0", rc=True, apply=True)
        self.assertEqual(self.git.remote_tags, {"v1.4.0-RC1": tag})

    def test_rc_after_stable_is_rejected(self):
        # Once a base version is stable, RC mode must not publish more candidates for it.
        self.tag("v1.4.0")
        with self.assertRaisesRegex(release.ReleaseError, "Stable tag.*already exists"):
            self.manager.run("1.4.0", rc=True, apply=True)

    def test_branch_moved_during_ci_inspection_stops_tagging(self):
        # A green CI result cannot authorize tagging after the remote branch moves to another commit.
        moved = self.git.commit(self.git.commits[self.initial])
        self.github.on_runs = lambda: self.git.remote_branches.update({"1.4": moved})
        with self.assertRaisesRegex(release.ReleaseError, "changed during inspection"):
            self.manager.run("1.4.0", apply=True)
        self.assertEqual(self.git.pushes, [])

    def test_pushes_explicitly_disable_follow_tags(self):
        # Explicit release pushes must disable automatic inclusion of unrelated local tags.
        self.git.tag("v9.9.9", self.initial, "Unpublished local tag")
        self.manager.run("1.4.0", apply=True)
        pushes = [call.args[0] for call in self.cli.call_args_list if "push" in call.args[0]]
        self.assertEqual(len(pushes), 2)
        self.assertTrue(all("--no-follow-tags" in command for command in pushes))
        self.assertEqual(list(self.git.remote_tags), ["v1.4.0"])

    def test_concurrently_created_branch_is_not_overwritten(self):
        # A branch created after inspection must cause the creation lease to fail, preserving its head.
        head = self.publish_change({"new.txt": b"New release commit"})
        del self.git.remote_branches["1.4"]
        self.git.before_push = lambda: self.git.remote_branches.update({"1.4": self.initial})
        with self.assertRaisesRegex(release.ReleaseError, "stale branch lease"):
            self.manager.run("1.4.0", rc=True, apply=True)
        pushes = [call.args[0] for call in self.cli.call_args_list if "push" in call.args[0]]
        self.assertIn("--force-with-lease=refs/heads/1.4:", pushes[0])
        self.assertEqual(self.git.remote_branches["1.4"], self.initial)
        self.assertEqual(self.git.pushes, [])
        self.assertEqual(self.git.head, head)
        self.assertEqual(self.git.remote_branches["master"], head)


class CommandAndApiTests(unittest.TestCase):
    def test_version_requires_bare_semver(self):
        for value in ("v1.4.0", "1.4.0-RC1", "1.4.0-SNAPSHOT", "01.4.0", "1.4", "1.4.0\n"):
            with self.subTest(value=value), self.assertRaises(release.ReleaseError):
                release.version_tuple(value)

    def test_origin_url_formats(self):
        for url in ("https://github.com/org/repo.git", "git@github.com:org/repo.git", "ssh://git@github.com/org/repo.git"):
            self.assertEqual(release.github_repository(url), ("github.com", "org/repo"))

    def test_cli_requires_apply_explicitly(self):
        for args, apply in ((["--version", "1.4.0"], False), (["--version", "1.4.0", "--apply"], True)):
            with patch.object(sys, "argv", ["release.py", *args]), \
                    patch.object(release, "Release") as manager, patch.object(release.shutil, "which", return_value="tool"):
                release.main()
                self.assertEqual(manager.return_value.run.call_args.kwargs["apply"], apply)

    def test_help_imports_do_not_create_bytecode_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            maintainer = root / "maintainer"
            scripts = root / "scripts"
            maintainer.mkdir()
            scripts.mkdir()
            source = Path(release.__file__)
            shutil.copyfile(source, maintainer / "release.py")
            for name in ("config.py", "release_notes.py"):
                shutil.copyfile(source.parent.parent / "scripts" / name, scripts / name)
            result = subprocess.run([sys.executable, str(maintainer / "release.py"), "--help"],
                                    cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--apply", result.stdout)
            self.assertNotIn("--dry-run", result.stdout)
            self.assertEqual(list(root.rglob("__pycache__")), [])

    def test_github_reads_every_page_and_decodes_committed_content(self):
        with patch.object(release, "command") as command:
            github = release.GitHub("git@github.com:org/repo.git", Path("/tmp"))
            command.return_value = subprocess.CompletedProcess([], 0, '[{"workflow_runs":[{"id":1}]},{"workflow_runs":[{"id":2}]}]', "")
            self.assertEqual(github.runs("1.4", "abc"), [{"id": 1}, {"id": 2}])
            self.assertIn("--paginate", command.call_args.args)
            self.assertIn("--slurp", command.call_args.args)
            command.return_value = subprocess.CompletedProcess([], 0, '{"encoding":"base64","content":"bm90ZXM="}', "")
            self.assertEqual(github.file("abc", "release_notes/1.4.md"), "notes")
            command.return_value = subprocess.CompletedProcess([], 1, "", "gh: Not Found (HTTP 404)")
            self.assertIsNone(github.file("abc", "missing.md"))
            command.return_value = subprocess.CompletedProcess([], 1, "", "gh: Forbidden (HTTP 403)")
            with self.assertRaisesRegex(release.ReleaseError, "Forbidden"):
                github.file("abc", "release_notes/1.4.md")


if __name__ == "__main__":
    unittest.main()
