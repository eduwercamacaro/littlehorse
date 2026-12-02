# LittleHorse Release Manager

A set of Python scripts to automate the release process for the [LittleHorse](https://github.com/littlehorse-enterprises/littlehorse) monorepo.

## Overview

This document describes the end-to-end workflow—from version bumping and tagging to publishing artifacts and generating changelogs—so that releases are repeatable, auditable, and less error-prone.

## Release Artifacts

A full LittleHorse release produces the following artifacts:

| Artifact | Registry / Distribution                                             | Source |
|---|---------------------------------------------------------------------|---|
| **LH Server** | GHCR or Docker Hub (`littlehorse/lh-server`)                 | `server/` |
| **LH Dashboard** | GHCR or Docker Hub (`littlehorse/lh-dashboard`)                     | `dashboard/` |
| **LH Standalone** | GHCR or Docker Hub (`littlehorse/lh-standalone`)                            | `docker/standalone/` |
| **LH Canary** | GHCR or Docker Hub (`littlehorse/lh-canary`)                                | `canary/` |
| **lhctl** | GHCR or Docker Hub (`littlehorse/lhctl`) / GitHub Release                   | `lhctl/` |
| **sdk-java** | Maven Central (`io.littlehorse:sdk-java`)                           | `sdk-java/` |
| **test-utils** | Maven Central (`io.littlehorse:test-utils`)                         | `test-utils/` |
| **test-utils-container** | Maven Central (`io.littlehorse:test-utils-container`)               | `test-utils-container/` |
| **sdk-python** | PyPI (`littlehorse-client`)                                         | `sdk-python/` |
| **sdk-js** | npm (`littlehorse-client`)                                          | `sdk-js/` |
| **sdk-go** | Go module (`github.com/littlehorse-enterprises/littlehorse/sdk-go`) | `sdk-go/` |
| **sdk-dotnet** | NuGet (`LittleHorseSDK`)                                            | `sdk-dotnet/` |

## Versioning

The project follows [Semantic Versioning](https://semver.org) (`MAJOR.MINOR.PATCH`). Git tags use a `v` prefix (e.g. `v1.2.0`) because the Go module system requires it; the `v` is stripped from all other published artifact versions.

### Version File

The version is defined in a single place:

| File | Field | Example |
|---|---|---|
| `gradle.properties` | `version` | `1.1.0-SNAPSHOT` |

All other manifests (`sdk-python/pyproject.toml`, `sdk-js/package.json`, `sdk-dotnet/LittleHorse.Sdk/LittleHorse.Sdk.csproj`) have their versions set at publish time by the CI pipeline. The Go SDK version is derived from the Git tag automatically. For snapshots, the patch version is stripped at publish time (e.g. `1.1.0-SNAPSHOT` → `1.1-SNAPSHOT`).

## Creating Release Tags

Use [`maintainer/release.py`](maintainer/release.py) from a clean checkout of
`master` that exactly matches `origin/master` (no uncommitted files, unpublished
commits, or commits to pull). Install Python 3.10+, Git, and the GitHub CLI, and
authenticate `gh` for the host used by `origin`. Git must also be able to push to
that repository. The command does not prompt for confirmation.

**The default is a read-only preview.** It queries remote refs and GitHub without
fetching objects, changing files or refs, creating worktrees, or pushing anything.
There is no `--dry-run` flag; only `--apply` enables changes.

```bash
# Preview the next RC or a stable release. Supply a bare version without suffixes.
python3 release-manager/maintainer/release.py --version 1.4.0 --next-rc
python3 release-manager/maintainer/release.py --version 1.4.0

# Execute the corresponding release.
python3 release-manager/maintainer/release.py --version 1.4.0 --next-rc --apply
python3 release-manager/maintainer/release.py --version 1.4.0 --apply
```

For both stable and RC releases, the target branch is `X.Y` (for example, `1.4`).
If it is missing, `--apply` creates it from the current remote `master`, pushes it
to `origin`, and exits with a message to wait for CI. Rerun the same command once
the branch's pipelines have succeeded. Existing release branches use their remote
head; local release branches are not used or modified.

The exact release commit must contain nonempty [release notes](#release-notes).
The command never generates, copies, or cherry-picks notes. It checks the latest
run/attempt of every push-triggered workflow for that exact branch and commit.
All must finish successfully. Missing, queued, running, failed, cancelled, or
otherwise unsuccessful results stop the command with a nonzero exit status and
available run links. It does not wait, dispatch workflows, or retry pipelines;
normal pushes trigger the configured workflows. Other branches' runs, PR tests,
manual runs, and the later tag-triggered publishing workflow do not satisfy this
gate.

The script creates an annotated tag (`Release X.Y.Z` or `Release X.Y.Z-RC<N>`)
and pushes it to `origin`, which starts the existing release publishing workflow.
`--next-rc` selects one more than the highest remote RC number for that exact
version, starting at `RC1`. An existing stable tag prevents further RCs for that
version. A stable release does not require an earlier RC.

After a stable tag is pushed, only `master`'s `gradle.properties` is changed to the
next minor snapshot: `1.4.0` or `1.4.2` advances development to `1.5.0-SNAPSHOT`.
An equal or newer master version is left unchanged. The release branch keeps its
existing snapshot version, and SDK manifests continue to receive their artifact
versions during publishing. RC releases do not bump master.

Apply operations use temporary detached worktrees. Your checkout stays on
`master` and is fast-forwarded after the master update. Pushes never overwrite a
conflicting tag or branch. Remote changes detected during inspection stop the
release so it can be inspected again.

Reruns reuse a stable tag, or the latest RC tag, that already points to the release
branch's current commit. They do not create another RC for identical code. If the
tag push succeeded but the master bump failed, the error reports partial completion;
rerun with `--apply` to finish the bump without recreating the tag. Already-pushed
tags are retained, and recovery does not require another CI run for that tag. If
the master push succeeded but the local fast-forward failed, synchronize local
`master` before rerunning.

Preview reports the branch, commit, notes, annotated tag, CI status, and any master
bump. Unmet prerequisites also produce a nonzero preview exit status; no release
changes are made.

## Release Types

### 1. Snapshot Releases

Snapshots are development builds published from `master` and `X.Y` release branches. They let consumers test unreleased features without waiting for a formal release.

- **Version format:** `X.Y-SNAPSHOT` (e.g. `1.1-SNAPSHOT`). The patch version from `gradle.properties` is stripped — only the major and minor components are used.
  - For example, if `gradle.properties` contains `1.1.7-SNAPSHOT`, the snapshot is published as `1.1-SNAPSHOT`.
- **Trigger:** Automatically on every push to `master` or an `X.Y` release branch via the [`publish-snapshots`](../.github/workflows/publish-snapshots.yml) GitHub Actions workflow. Can also be triggered manually via `workflow_dispatch`.
- **Published to:**
  - **Maven:** Sonatype snapshot repository (`https://central.sonatype.com/repository/maven-snapshots/`).
  - **PyPI:** Not published (snapshots are Maven-only; Python users install from source).
  - **npm:** Not published (snapshot builds are Maven-only).
  - **Docker:** Optional — images can be tagged `X.Y-SNAPSHOT` or `latest-snapshot`.
- **No Git tag is created.**

The entire process is automated by the [`publish-snapshots.yml`](../.github/workflows/publish-snapshots.yml) GitHub Actions workflow.

---

### 2. Release Candidates

Release candidates (RC) are pre-release versions intended for final validation before a stable release. They allow the team and early adopters to test the exact bits that will become the final release.

> **Important:** Release candidates can only be tagged on a **release branch** (e.g. `1.0`). They must never be tagged directly on `master`.

- **Version format:** `X.Y.Z-RC<N>` (e.g. `1.0.0-RC1`, `1.0.0-RC2`).
- **Git tag:** `vX.Y.Z-RC<N>` (e.g. `v1.0.0-RC1`).
- **Branch:** `X.Y` (e.g. `1.0`). The release branch is created from `master` when the first RC is cut.
- **Published to:** Same registries as stable releases but with the RC version qualifier.
  - Maven Central will treat `-RC1` as a regular (non-snapshot) release.
  - PyPI supports pre-release versions (`1.0.0rc1` per [PEP 440](https://peps.python.org/pep-0440/)).
  - npm supports pre-release tags (`1.0.0-RC1` published under the `next` dist-tag).
  - NuGet supports pre-release versions (`1.0.0-RC1`).
  - Docker images are tagged `X.Y.Z-RC<N>`.

**Workflow:**

1. Confirm no open blockers for the target milestone.
2. Preview and apply `release.py --version X.Y.Z --next-rc` as described
   [above](#creating-release-tags). The command creates a missing branch, checks
   notes and CI, and pushes the next annotated RC tag. Publishing derives artifact
   versions from that tag without changing the release branch's version file.
3. **Validation** — Stakeholders test the RC. If issues are found:
   - Fix them on `master` first.
   - Cherry-pick the fixes onto the `X.Y` branch using the [`cherry-pick` (TODO)](../.github/workflows/cherry-pick.yml) workflow.
   - Cut `RC<N+1>` from the release branch.

---

### 3. Major Releases

A major release introduces breaking changes to the public API (protobuf schemas, SDK interfaces, server behavior).

- **Version format:** `X.0.0` where `X` is incremented (e.g. `1.0.0` → `2.0.0`).
- **Git tag:** `vX.0.0`.
- **Branch:** `X.0`, created from `origin/master` if missing.

**Workflow:**

1. Confirm breaking changes are documented and migration guides are ready.
2. Preview and apply `release.py --version X.0.0` as described
   [above](#creating-release-tags). The command tags the green release commit,
   then advances `master` to `X.1.0-SNAPSHOT` unless already at or beyond it.
3. Validate the published artifacts and announce the release.

---

### 4. Minor Releases

A minor release adds new functionality in a backward-compatible manner.

- **Version format:** `X.Y.0` where `Y` is incremented (e.g. `1.1.0` → `1.2.0`).
- **Git tag:** `vX.Y.0`.
- **Branch:** `X.Y`, created from `origin/master` if missing.

**Workflow:**

1. Confirm no open blockers for the target milestone; optionally validate RCs.
2. Preview and apply `release.py --version X.Y.0` as described
   [above](#creating-release-tags). The command checks the `X.Y` branch's CI,
   pushes its tag, and advances `master` to `X.(Y+1).0-SNAPSHOT` if needed.
3. Validate the published artifacts and announce the release.

---

### 5. Patch Releases

A patch release contains only backward-compatible bug fixes. Patches are typically cherry-picked onto the corresponding `X.Y` branch.

- **Version format:** `X.Y.Z` where `Z` is incremented (e.g. `1.0.0` → `1.0.1`).
- **Git tag:** `vX.Y.Z`.
- **Branch:** `X.Y` (e.g. `1.0`), created from `origin/master` if missing.

**Workflow:**

1. **Cherry-pick fixes** — Fix on `master` first, then cherry-pick onto the `X.Y` branch using the [`cherry-pick`](../.github/workflows/cherry-pick.yml) GitHub Actions workflow. It takes a commit ID and a release branch as inputs, validates the commit is on `master`, and applies it to the target branch.
2. Verify each fix has a corresponding test.
3. Preview and apply `release.py --version X.Y.Z` as described
   [above](#creating-release-tags). The command checks notes and CI, pushes its tag,
   and advances `master` to `X.(Y+1).0-SNAPSHOT` only if not already at or beyond it.
4. Validate the published artifacts and announce the release.

---

## Automation Goals

The [`maintainer/`](maintainer/) subdirectory contains the local release command.
The [`scripts/`](scripts/) subdirectory contains utility Python scripts that are invoked by the GitHub Actions workflows under [`.github/workflows/`](../.github/workflows/) to automate the release process. They can also be run locally.

The scripts handle tasks such as:

- **Validation** — Pre-release checks: version consistency, branch constraints, clean Git tree, and snapshot format verification.
- **Version extraction** — Determining the current version from `gradle.properties` or Git tags.
- **Cherry-pick** — Safely cherry-picking a commit from `master` onto a release branch for patch releases.
- **Release notes** — Resolving the hand-written release notes file for a version (see [Release Notes](#release-notes)).
- **Release tags** — Read-only previews and explicit application of stable/RC releases.

### Running Locally

```bash
cd release-manager/scripts

python3 ../maintainer/release.py --version 1.2.0 --next-rc  # Run from synchronized master
python3 validate.py        --type minor --version 1.2.0  # Standalone validator: run on 1.2
python3 extract_version.py
python3 cherry_pick.py     abc123def 1.0
python3 release_notes.py   --version 1.2.0
```

## Release Notes

Release notes are hand-written (not generated from the Git history) and live in the [`release_notes/`](../release_notes) directory at the repo root. The GitHub Release body is taken verbatim from the matching file.

| Release | File |
|---|---|
| `v1.2.0` | `release_notes/1.2.0.md`, falling back to `release_notes/1.2.md` |
| `v1.2.0-RC1` | Same as `v1.2.0` (pre-release qualifiers are stripped) |
| `v1.1.2` | `release_notes/1.1.2.md` |

If no matching file exists, the [`release`](../.github/workflows/release.yml) workflow fails in its first job (`prepare`), before any artifact is published — so **write the release notes before tagging**.

Resolve the file for a version locally with:

```bash
python3 release-manager/scripts/release_notes.py --version 1.2.0            # prints the path
python3 release-manager/scripts/release_notes.py --version 1.2.0 --output CHANGELOG.md
```

### Running from GitHub Actions

```yaml
- name: Extract version
  run: |
    version=$(python3 release-manager/scripts/extract_version.py)
    echo "version=$version" >> $GITHUB_OUTPUT

- name: Validate
  run: python3 release-manager/scripts/validate.py --type snapshot --version ${{ env.VERSION }}
```


### Testing the Scripts

Run both suites from the repository root:

```bash
python3 -B -m unittest discover -s release-manager/scripts -p 'test_*.py'
python3 -B -m unittest discover -s release-manager/maintainer -p 'test_*.py'
```

Release-flow tests mock all Git CLI calls at the subprocess boundary and simulate
GitHub responses with in-memory fixtures. They create no Git repositories and do
not read Git configuration or execute Git commands. An additional guard fails a
test if it attempts to launch an external process. Temporary directories hold only
file fixtures for preview, worktree, and version-bump checks. These tests validate
release orchestration and command arguments; they do not validate real Git
transport or repository behavior.

## Prerequisites

- Python ≥ 3.10
- Git
- Authenticated GitHub CLI (`gh`) for `release.py`
