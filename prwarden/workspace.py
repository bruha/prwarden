import filecmp
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import Callable, Iterable, Optional, Sequence, Type

try:
    import fcntl
except ImportError:  # Windows, where leftover folders are told apart by age alone.
    fcntl = None  # type: ignore[assignment]

from . import progress
from .commands import CommandError, run_cmd
from .github import run_git_for
from .models import DependencyLink, HistoryCommit, PullRequest, Repository


class WorkspaceError(RuntimeError):
    """Raised when an exact pull-request workspace cannot be prepared."""


DEPENDENCY_DIRECTORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "node_modules",
        ("bun.lock", "bun.lockb", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"),
    ),
)


CLONE_TIMEOUT_SECONDS = 1800
# The attribute GitHub reads to collapse a machine-made file in a pull request.
GENERATED_ATTRIBUTE = "linguist-generated"
# `git check-attr --source`, which reads attributes from a commit rather than from
# the working tree, arrived in Git 2.40.
ATTRIBUTE_SOURCE_GIT = (2, 40)
GIT_VERSION_PATTERN = re.compile(r"git version (\d+)\.(\d+)")


class UnsupportedGitError(WorkspaceError):
    """Raised when the installed Git cannot read attributes from a commit."""


def _git_version() -> "Optional[tuple[int, int]]":
    """Return the installed Git's major and minor version, or None when unknown."""

    try:
        match = GIT_VERSION_PATTERN.search(run_cmd(["git", "--version"]))
    except CommandError:
        return None
    return (int(match.group(1)), int(match.group(2))) if match else None


def ensure_managed_checkout(repository: Repository) -> Path:
    """Clone a repository PR Warden manages itself the first time it is needed.

    The clone carries Git objects only: every review reads its own detached
    worktree, so the clone's own working tree is never checked out. It is made in a
    temporary directory beside its final place and renamed there once complete, so
    an interrupted clone is never mistaken for a finished one. The caller holds the
    checkout lock, which keeps two reviews in this process from cloning it twice.
    """

    checkout = repository.path
    if checkout is None or not repository.managed_checkout:
        raise WorkspaceError(f"{repository.slug} is not a managed clone")
    if (checkout / ".git").exists():
        return checkout
    checkout.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(
        tempfile.mkdtemp(prefix=f".{checkout.name}.partial-", dir=checkout.parent)
    )
    print(f"    - Cloning {repository.slug} into {checkout}, once", flush=True)
    try:
        run_git_for(
            repository,
            [
                "clone",
                "--quiet",
                "--no-checkout",
                f"https://github.com/{repository.slug}.git",
                str(partial),
            ],
            timeout_seconds=CLONE_TIMEOUT_SECONDS,
        )
        # A run started at the same time may have finished first; its clone wins.
        if not (checkout / ".git").exists():
            os.replace(partial, checkout)
    except (CommandError, OSError) as error:
        raise WorkspaceError(f"Cannot clone {repository.slug}: {error}") from error
    finally:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
    return checkout


def remote_matches_slug(remote_url: str, slug: str) -> bool:
    pattern = re.compile(rf"(?:[:/]){re.escape(slug)}(?:\.git)?/?$")
    return bool(pattern.search(remote_url.strip()))


def _identical_lockfiles(
    worktree: Path,
    checkout: Path,
    lockfile_names: tuple[str, ...],
) -> "tuple[tuple[str, ...], Optional[str]]":
    """Return the lockfiles proving both trees resolve dependencies identically.

    The second element explains why they do not, so a run can report whether a
    pull request changed its dependencies or the local checkout has drifted from
    the head being reviewed. Both leave installed contents untrustworthy as
    whole-directory evidence, but only one of them is worth fixing locally.
    """

    matched: list[str] = []
    for name in lockfile_names:
        head_lockfile = worktree / name
        if not head_lockfile.is_file():
            continue
        checkout_lockfile = checkout / name
        if not checkout_lockfile.is_file():
            return (), f"{name} is missing from the local checkout"
        try:
            if not filecmp.cmp(head_lockfile, checkout_lockfile, shallow=False):
                return (), f"{name} differs from the local checkout"
        except OSError:
            return (), f"{name} could not be compared with the local checkout"
        matched.append(name)
    if not matched:
        return (), "the reviewed head declares no known lockfile"
    return tuple(matched), None


MAX_LINKED_PACKAGES = 4000


def _npm_resolved_versions(raw: str) -> "Optional[dict[str, str]]":
    """Read top-level resolved versions from an npm lockfile."""
    try:
        document = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(document, dict):
        return None
    versions: "dict[str, str]" = {}
    packages = document.get("packages")
    if isinstance(packages, dict):
        for key, entry in packages.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            if not key.startswith("node_modules/"):
                continue
            name = key[len("node_modules/") :]
            # A nested path describes one dependency's private copy, which is
            # not the version the workspace resolves for that name.
            if "node_modules/" in name:
                continue
            version = entry.get("version")
            if isinstance(version, str) and version:
                versions[name] = version
        return versions
    dependencies = document.get("dependencies")
    if isinstance(dependencies, dict):
        for name, entry in dependencies.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            version = entry.get("version")
            if isinstance(version, str) and version:
                versions[name] = version
        return versions
    return None


_BUN_PACKAGE_LINE = re.compile(r'^\s*"(?P<name>[^"]+)":\s*\[\s*"(?P<spec>[^"]+)"')


def _bun_resolved_versions(raw: str) -> "Optional[dict[str, str]]":
    """Read resolved versions from a bun lockfile.

    Bun writes JSON with trailing commas, which no standard-library parser
    accepts, so each package line is read on its own. A line that does not match
    is skipped: missing a package costs one piece of evidence, while guessing at
    one would present the wrong version as fact.
    """
    versions: "dict[str, str]" = {}
    inside = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not inside:
            inside = stripped.startswith('"packages"')
            continue
        if stripped in ("}", "},"):
            break
        match = _BUN_PACKAGE_LINE.match(line)
        if match is None:
            continue
        name, _, version = match.group("spec").rpartition("@")
        if name and version and name == match.group("name"):
            versions[name] = version
    return versions or None


_LOCKFILE_READERS = {
    "bun.lock": _bun_resolved_versions,
    "package-lock.json": _npm_resolved_versions,
}


def _unchanged_packages(
    worktree: Path,
    checkout: Path,
    lockfile_names: tuple[str, ...],
) -> tuple[str, ...]:
    """Return packages both trees resolve to the same version.

    A lockfile that changed does not change every dependency, and the ones it
    leaves alone are still installed at the version the reviewed head resolves.
    Only formats this module can read contribute, and a package must agree in
    every readable lockfile the head declares.
    """

    agreed: "Optional[set[str]]" = None
    for name in lockfile_names:
        reader = _LOCKFILE_READERS.get(name)
        head_lockfile = worktree / name
        checkout_lockfile = checkout / name
        if reader is None or not head_lockfile.is_file():
            continue
        if not checkout_lockfile.is_file():
            return ()
        try:
            head_versions = reader(head_lockfile.read_text(encoding="utf-8"))
            checkout_versions = reader(
                checkout_lockfile.read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError):
            return ()
        if head_versions is None or checkout_versions is None:
            return ()
        matching = {
            package
            for package, version in head_versions.items()
            if checkout_versions.get(package) == version
        }
        agreed = matching if agreed is None else (agreed & matching)
    if not agreed:
        return ()
    return tuple(sorted(agreed)[:MAX_LINKED_PACKAGES])


_checkout_locks_guard = threading.Lock()
_checkout_locks: "dict[Path, threading.RLock]" = {}


def _checkout_lock(checkout: Optional[Path]) -> "threading.RLock":
    """Return the lock that serializes git work against one local checkout.

    Reviews run in parallel, and Git refuses concurrent index, ref, and
    worktree updates in the same repository. Preparing and removing a worktree
    is short, so serializing per checkout costs little; the long model
    invocation happens outside this lock.
    """
    key = Path(checkout) if checkout is not None else Path(".")
    try:
        key = key.resolve()
    except OSError:
        pass
    with _checkout_locks_guard:
        lock = _checkout_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _checkout_locks[key] = lock
        return lock


MAX_BASE_FILE_BYTES = 200_000
MAX_BASE_FILES = 60


def read_base_files(
    repository: Repository,
    commit: str,
    pathspecs: "tuple[str, ...]",
    wanted: "Callable[[str], bool]",
) -> "list[tuple[str, str]]":
    """Return the path and text of each wanted file in ``commit``, a trusted commit.

    The commit is fetched into the local checkout and read from Git's objects, never
    checked out, so nothing in the checkout or the review worktree changes. Only
    regular files under ``pathspecs`` that ``wanted`` accepts are read; one too large
    to be prose, or not UTF-8, is skipped.
    """

    checkout = repository.path
    if checkout is None:
        raise WorkspaceError(
            f"Repository {repository.slug} needs a local checkout path"
        )
    fetch = [
        "-C",
        str(checkout),
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "origin",
        commit,
    ]
    documents: "list[tuple[str, str]]" = []
    try:
        with _checkout_lock(checkout):
            _fetch_trusted_commit(repository, fetch)
            listing = run_cmd(
                ["git", "-C", str(checkout), "ls-tree", "-r", "-l", "-z", commit, "--"]
                + list(pathspecs)
            )
            entries = []
            for entry in listing.split("\0"):
                metadata, _, path = entry.partition("\t")
                fields = metadata.split()
                if len(fields) != 4 or not path or not wanted(path):
                    continue
                mode, kind, blob, size = fields
                if kind != "blob" or mode not in ("100644", "100755"):
                    continue
                if not size.isdigit() or not 0 < int(size) <= MAX_BASE_FILE_BYTES:
                    continue
                entries.append((path, blob))
            for path, blob in entries[:MAX_BASE_FILES]:
                try:
                    text = run_cmd(
                        ["git", "-C", str(checkout), "cat-file", "blob", blob]
                    )
                except UnicodeDecodeError:
                    continue
                documents.append((path, text))
    except CommandError as error:
        raise WorkspaceError(
            f"Cannot read {repository.slug} at {commit[:12]}: {error}"
        ) from error
    return documents


def merge_base_commit(repository: Repository, head: str, base_commit: str) -> str:
    """Return the commit a pull request's diff is taken from: where it left its base.

    The head is already in the checkout, fetched for the review; the base commit is
    fetched like any trusted commit. Nothing is checked out.
    """

    checkout = repository.path
    if checkout is None:
        raise WorkspaceError(
            f"Repository {repository.slug} needs a local checkout path"
        )
    fetch = [
        "-C",
        str(checkout),
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "origin",
        base_commit,
    ]
    try:
        with _checkout_lock(checkout):
            _fetch_trusted_commit(repository, fetch)
            return run_cmd(
                ["git", "-C", str(checkout), "merge-base", head, base_commit]
            ).strip()
    except CommandError as error:
        raise WorkspaceError(
            f"Cannot find where {head[:12]} left {base_commit[:12]} in "
            f"{repository.slug}: {error}"
        ) from error


FETCH_TIMEOUT_SECONDS = 180
# A checkout is local, so time running out says the host stalled; one more try.
WORKTREE_ADD_TIMEOUT_SECONDS = 180
WORKTREE_ADD_RETRIES = 1
WORKTREE_ADD_RETRY_DELAY_SECONDS = 15
# One more attempt after a fetch that failed for a reason that passes. A fetch only
# reads, so repeating it is safe, and the usual reason one fails is a slow or
# dropped connection to GitHub: two scheduled runs each lost a review to a PR-head
# fetch that hit its timeout, and the same fetch took seconds on the next run.
FETCH_RETRIES = 1


def _fetch(repository: Repository, fetch: "list[str]") -> None:
    """Run one `git fetch` against GitHub, retried once when the failure is transient.

    A timeout, a reset connection, or GitHub closing the SSH handshake counts; a
    missing commit or a refused login fails at once, as before.
    """

    options = {
        "timeout_seconds": FETCH_TIMEOUT_SECONDS,
        "retry_transient": True,
        "retry_attempts": FETCH_RETRIES,
    }
    if repository.managed_checkout:
        run_git_for(repository, fetch, **options)
    else:
        run_cmd(["git", *fetch], **options)


def _fetch_trusted_commit(repository: Repository, fetch: "list[str]") -> None:
    """Fetch a trusted commit into the local checkout; the caller holds its lock."""

    if repository.managed_checkout:
        ensure_managed_checkout(repository)
    _fetch(repository, fetch)


HISTORY_COMMITS_PER_FILE = 3
MAX_HISTORY_COMMITS = 12
MAX_HISTORY_SUBJECT_CHARACTERS = 200
MAX_HISTORY_BODY_CHARACTERS = 500
# Git refuses a commit message holding a NUL byte, so with `-z` each field ends in
# one and each commit has exactly five; output that does not split that way is an
# error, never a guess. A whitespace separator would not do: the command's
# output is stripped, and Python counts the ASCII unit and record separators as
# whitespace, which would lose the last commit when its body is empty.
HISTORY_FORMAT = "%H%x00%ct%x00%cs%x00%s%x00%b"
HISTORY_FIELDS = 5


def _capped(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def read_file_history(
    repository: Repository,
    commit: str,
    paths: "Sequence[str]",
    per_file: int = HISTORY_COMMITS_PER_FILE,
) -> "tuple[HistoryCommit, ...]":
    """Return the latest commits reachable from ``commit`` that touched ``paths``.

    ``commit`` is the base branch's tip, a trusted commit, so the history is what
    the team merged, never what the pull request wrote. Read from the local
    checkout's objects with merges left out, since a merge's message says which
    branch arrived and not why the code changed. A commit touching several of the
    paths is returned once, naming them all, newest first, at most
    MAX_HISTORY_COMMITS in all. Each path goes after `--`, so no file name is read
    as an option.
    """

    if not paths:
        return ()
    checkout = repository.path
    if checkout is None:
        raise WorkspaceError(
            f"Repository {repository.slug} needs a local checkout path"
        )
    fetch = [
        "-C",
        str(checkout),
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "origin",
        commit,
    ]
    entries: "dict[str, list]" = {}
    order: "list[str]" = []
    try:
        with _checkout_lock(checkout):
            _fetch_trusted_commit(repository, fetch)
            for path in paths:
                output = run_cmd(
                    [
                        "git",
                        "-C",
                        str(checkout),
                        "log",
                        "-z",
                        "--no-merges",
                        "--no-show-signature",
                        f"--max-count={per_file}",
                        f"--format={HISTORY_FORMAT}",
                        commit,
                        "--",
                        path,
                    ]
                )
                fields = output.split("\0")
                if fields[-1] == "":
                    fields.pop()
                if len(fields) % HISTORY_FIELDS:
                    raise WorkspaceError(
                        f"Cannot read the history of {repository.slug}: "
                        "git log printed an unexpected format"
                    )
                for start in range(0, len(fields), HISTORY_FIELDS):
                    sha, stamp, date, subject, body = fields[
                        start : start + HISTORY_FIELDS
                    ]
                    if not sha or not stamp.isdigit():
                        raise WorkspaceError(
                            f"Cannot read the history of {repository.slug}: "
                            "git log printed an unexpected format"
                        )
                    if sha not in entries:
                        entries[sha] = [int(stamp), date, subject, body, []]
                        order.append(sha)
                    if path not in entries[sha][4]:
                        entries[sha][4].append(path)
    except (CommandError, UnicodeDecodeError) as error:
        raise WorkspaceError(
            f"Cannot read the history of {repository.slug} at {commit[:12]}: {error}"
        ) from error
    # The sort is stable, so commits made in the same second keep Git's order.
    order.sort(key=lambda sha: entries[sha][0], reverse=True)
    return tuple(
        HistoryCommit(
            commit=sha[:12],
            date=entries[sha][1],
            subject=_capped(
                " ".join(entries[sha][2].split()), MAX_HISTORY_SUBJECT_CHARACTERS
            ),
            body=_capped(entries[sha][3], MAX_HISTORY_BODY_CHARACTERS),
            paths=tuple(entries[sha][4]),
        )
        for sha in order[:MAX_HISTORY_COMMITS]
    )


def read_generated_marks(
    repository: Repository,
    commit: str,
    paths: "Sequence[str]",
) -> "dict[str, Optional[bool]]":
    """Return how ``commit``, a trusted commit, marks each path as generated.

    True where its `.gitattributes` set `linguist-generated`, the mark GitHub reads
    to collapse a machine-made file in a diff, False where they unset it or set it
    false, and None where they say nothing. Git does the matching itself, so nested
    files, later lines overriding earlier ones, and negations mean what they mean
    to Git and GitHub. `--source` reads the commit's own files rather than the
    checkout's, which may sit on any branch; it needs Git 2.40, and an older Git
    fails here like an unreadable commit. The paths go on standard input, so no
    file name is ever read as an option.
    """

    if not paths:
        return {}
    version = _git_version()
    if version is not None and version < ATTRIBUTE_SOURCE_GIT:
        raise UnsupportedGitError(
            f"Git {version[0]}.{version[1]} cannot read attributes from a commit; "
            f"Git {ATTRIBUTE_SOURCE_GIT[0]}.{ATTRIBUTE_SOURCE_GIT[1]} or newer can"
        )
    checkout = repository.path
    if checkout is None:
        raise WorkspaceError(
            f"Repository {repository.slug} needs a local checkout path"
        )
    fetch = [
        "-C",
        str(checkout),
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "origin",
        commit,
    ]
    try:
        with _checkout_lock(checkout):
            _fetch_trusted_commit(repository, fetch)
            output = run_cmd(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "check-attr",
                    "-z",
                    "--stdin",
                    f"--source={commit}",
                    GENERATED_ATTRIBUTE,
                ],
                input_text="".join(f"{path}\0" for path in paths),
            )
    except CommandError as error:
        raise WorkspaceError(
            f"Cannot read the {GENERATED_ATTRIBUTE} marks of {repository.slug} at "
            f"{commit[:12]}: {error}"
        ) from error
    fields = output.split("\0")
    marks: "dict[str, Optional[bool]]" = {}
    for index in range(0, len(fields) - 2, 3):
        path, attribute, value = fields[index : index + 3]
        if attribute != GENERATED_ATTRIBUTE:
            continue
        if value in ("set", "true"):
            marks[path] = True
        elif value in ("unset", "false"):
            marks[path] = False
    return {path: marks.get(path) for path in paths}


# Beside each review folder, the file its review holds locked while the folder is in
# use. The operating system drops the lock when the process ends, however it ends.
WORKSPACE_LOCK_SUFFIX = ".lock"
# A folder without a lock file was made by a version that took none, and a review
# that started this long ago is no longer running.
UNLOCKED_WORKSPACE_AGE_SECONDS = 24 * 60 * 60
# `worktree add` locks the worktree it is making until it finishes, so one stopped
# partway stays locked, and only a second --force removes a locked worktree.
_FORCE_REMOVE = ("worktree", "remove", "--force", "--force")


def _lock_now(descriptor: int) -> bool:
    """Lock an open file exclusively, without waiting; False if another holds it."""
    if fcntl is None:
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _lock_path(path: Path) -> Path:
    return path.with_name(path.name + WORKSPACE_LOCK_SUFFIX)


def _claim_workspace(root: Path, prefix: str) -> "tuple[Path, int]":
    """Reserve a fresh review folder name, locked before anything is made there.

    The lock file is created first and the folder's name is taken from it, so a run
    clearing leftovers never sees a folder of a live review without its lock.
    """
    while True:
        descriptor, name = tempfile.mkstemp(
            prefix=prefix, suffix=WORKSPACE_LOCK_SUFFIX, dir=root
        )
        lock = Path(name)
        path = lock.with_name(lock.name[: -len(WORKSPACE_LOCK_SUFFIX)])
        try:
            # A run clearing leftovers may have locked and removed the new file
            # between its creation and this lock; then it is no longer this one's.
            if (
                _lock_now(descriptor)
                and os.fstat(descriptor).st_ino == lock.stat().st_ino
                and not os.path.lexists(path)
            ):
                return path, descriptor
        except OSError:
            pass
        os.close(descriptor)
        try:
            lock.unlink()
        except OSError:
            pass


def _registered_workspaces(checkout: Path, root: Path) -> "list[Path]":
    """Return the worktrees a checkout has registered inside the review folder."""
    try:
        listing = run_cmd(
            ["git", "-C", str(checkout), "worktree", "list", "--porcelain"]
        )
    except CommandError:
        return []
    registered = []
    for line in listing.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[len("worktree ") :])
        if path.parent == root:
            registered.append(path)
    return registered


def _unregister(checkout: Path, path: Path) -> Optional[str]:
    """Drop a checkout's record of a removed worktree; the problem, if any."""
    with _checkout_lock(checkout):
        try:
            run_cmd(["git", "-C", str(checkout), *_FORCE_REMOVE, str(path)])
            return None
        except CommandError:
            pass
        try:
            run_cmd(["git", "-C", str(checkout), "worktree", "prune"])
        except CommandError as error:
            return f"Cannot unregister {path.name} from {checkout}: {error}"
    return None


def remove_leftover_workspaces(
    workspace_root: Path,
    checkouts: Iterable[Path],
    *,
    now: Optional[float] = None,
) -> "tuple[list[str], list[str]]":
    """Remove review folders no running review uses, and Git's records of them.

    A review removes its own folder when it ends, so a folder left is from a run
    that was killed or whose Git command was stopped partway. Nothing reads such a
    folder again. One whose lock no process holds is removed, and so is one made
    before folders had locks, once it is a day old. A checkout's record of a
    worktree in this folder that is gone is dropped too, since a locked record is
    never pruned by Git itself.

    Returns the names removed and the problems met; a problem never stops a run.
    """
    current = time.time() if now is None else now
    try:
        root = workspace_root.resolve()
    except OSError:
        root = workspace_root
    candidates: "dict[Path, list[Path]]" = {}
    try:
        entries = list(os.scandir(root))
    except OSError:
        entries = []
    for entry in entries:
        path = Path(entry.path)
        if entry.name.endswith(WORKSPACE_LOCK_SUFFIX) and entry.is_file(
            follow_symlinks=False
        ):
            candidates.setdefault(
                path.with_name(entry.name[: -len(WORKSPACE_LOCK_SUFFIX)]), []
            )
        elif entry.is_dir(follow_symlinks=False):
            candidates.setdefault(path, [])
    for checkout in checkouts:
        if not checkout.is_dir():
            continue
        for path in _registered_workspaces(checkout, root):
            candidates.setdefault(path, []).append(checkout)

    removed: "list[str]" = []
    problems: "list[str]" = []
    for path, registered_in in sorted(candidates.items()):
        lock = _lock_path(path)
        descriptor: Optional[int] = None
        try:
            if os.path.lexists(lock):
                try:
                    descriptor = os.open(lock, os.O_RDWR)
                except OSError:
                    continue
                if fcntl is None:
                    age = current - os.fstat(descriptor).st_mtime
                    if age < UNLOCKED_WORKSPACE_AGE_SECONDS:
                        continue
                elif not _lock_now(descriptor):
                    continue
            elif os.path.lexists(path):
                try:
                    age = current - path.lstat().st_mtime
                except OSError:
                    continue
                if age < UNLOCKED_WORKSPACE_AGE_SECONDS:
                    continue
            existed = os.path.lexists(path)
            if existed:
                try:
                    shutil.rmtree(path)
                except OSError as error:
                    problems.append(f"Cannot remove {path.name}: {error}")
                    continue
            for checkout in registered_in:
                problem = _unregister(checkout, path)
                if problem is not None:
                    problems.append(problem)
            if descriptor is not None:
                try:
                    lock.unlink()
                except OSError:
                    pass
            if existed:
                removed.append(path.name)
        finally:
            if descriptor is not None:
                os.close(descriptor)
    return removed, problems


class ReviewWorkspace:
    def __init__(
        self,
        repository: Repository,
        pull_request: PullRequest,
        workspace_root: Path,
    ):
        self.repository = repository
        self.pull_request = pull_request
        self.workspace_root = workspace_root
        self.path: Optional[Path] = None
        self._lock_descriptor: Optional[int] = None
        self.dependency_links: tuple[DependencyLink, ...] = ()
        self.dependency_notes: tuple[str, ...] = ()

    def __enter__(self) -> Repository:
        checkout = self.repository.path
        if checkout is None:
            raise WorkspaceError(
                f"Repository {self.repository.slug} needs a local checkout path"
            )
        try:
            with _checkout_lock(checkout):
                if self.repository.managed_checkout:
                    ensure_managed_checkout(self.repository)
                return self._create(checkout)
        except BaseException:
            self._release()
            raise

    def _release(self) -> None:
        """Give up the folder's lock, and its lock file once the folder is gone."""
        if self._lock_descriptor is None:
            return
        try:
            if self.path is not None and not os.path.lexists(self.path):
                _lock_path(self.path).unlink()
        except OSError:
            pass
        finally:
            os.close(self._lock_descriptor)
            self._lock_descriptor = None

    def _create(self, checkout: Path) -> Repository:
        """Fetch the exact head and add its detached worktree."""
        if not checkout.is_dir():
            raise WorkspaceError(f"Configured checkout does not exist: {checkout}")

        try:
            inside_worktree = run_cmd(
                ["git", "-C", str(checkout), "rev-parse", "--is-inside-work-tree"]
            )
            if inside_worktree != "true":
                raise WorkspaceError(f"Configured checkout is not a Git worktree: {checkout}")
            remote_url = run_cmd(
                ["git", "-C", str(checkout), "remote", "get-url", "origin"]
            )
        except CommandError as error:
            raise WorkspaceError(
                f"Cannot validate configured checkout {checkout}: {error}"
            ) from error

        if not remote_matches_slug(remote_url, self.repository.slug):
            raise WorkspaceError(
                f"Checkout origin does not match {self.repository.slug}: {remote_url}"
            )

        self.workspace_root.mkdir(parents=True, exist_ok=True)
        safe_slug = self.repository.slug.replace("/", "-")
        prefix = (
            f"{safe_slug}-pr-{self.pull_request.number}-"
            f"{self.pull_request.head_sha[:12]}-"
        )
        self.path, self._lock_descriptor = _claim_workspace(self.workspace_root, prefix)

        fetch = [
            "-C",
            str(checkout),
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            "origin",
            self.pull_request.head_sha,
        ]
        try:
            # A clone of the operator's fetches with the operator's own Git
            # credentials; a managed clone has none, so GitHub CLI supplies them.
            _fetch(self.repository, fetch)
            run_cmd(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "cat-file",
                    "-e",
                    f"{self.pull_request.head_sha}^{{commit}}",
                ]
            )
            self._add_worktree(checkout, prefix)
        except CommandError as error:
            self._cleanup_failed_setup()
            raise WorkspaceError(
                f"Cannot prepare PR head {self.pull_request.head_sha[:12]} for "
                f"{self.repository.slug}#{self.pull_request.number}: {error}"
            ) from error

        self.dependency_links = self._link_installed_dependencies(checkout)

        return replace(self.repository, path=self.path)

    def _add_worktree(self, checkout: Path, prefix: str) -> None:
        """Check the fetched head out as a detached worktree, once more on a timeout.

        Checking out is local and takes about a second, so running out of time means
        the host was stalled, as on 2026-12-09, when five reviews in one run failed
        this way while every other command was slow too. That passes, so it is tried
        again, and in a fresh folder: the one the stopped attempt left may be
        registered half made, and is cleared first. Any other failure is reported at
        once.
        """

        for attempt in range(WORKTREE_ADD_RETRIES + 1):
            try:
                run_cmd(
                    [
                        "git",
                        "-C",
                        str(checkout),
                        "worktree",
                        "add",
                        "--quiet",
                        "--detach",
                        str(self.path),
                        self.pull_request.head_sha,
                    ],
                    timeout_seconds=WORKTREE_ADD_TIMEOUT_SECONDS,
                )
                return
            except CommandError as error:
                if attempt >= WORKTREE_ADD_RETRIES or not str(error).startswith(
                    "Command timed out"
                ):
                    raise
                progress.notify(
                    f"Checking out {self.pull_request.head_sha[:12]} timed out on "
                    f"attempt {attempt + 1}/{WORKTREE_ADD_RETRIES + 1}; retrying in "
                    f"{WORKTREE_ADD_RETRY_DELAY_SECONDS}s in a fresh folder"
                )
                # The fresh folder is claimed before the stopped one is let go, so
                # the root always holds a lock of this review's: another review
                # ending meanwhile removes the root only when it is empty.
                fresh = _claim_workspace(self.workspace_root, prefix)
                self._cleanup_failed_setup()
                self._release()
                self.path, self._lock_descriptor = fresh
                time.sleep(WORKTREE_ADD_RETRY_DELAY_SECONDS)

    def _link_installed_dependencies(self, checkout: Path) -> tuple[DependencyLink, ...]:
        """Expose the checkout's installed dependencies for read-only verification.

        The whole directory is linked when every known lockfile declared by the
        reviewed head is byte-identical to the configured checkout. When one
        differs, the dependencies it left alone are still installed at the version
        the head resolves, so those packages are linked individually rather than
        withholding all dependency evidence from a pull request that touched its
        lockfile. Every link is a symlink: cleanup unlinks it and never deletes the
        checkout's contents.
        """

        if self.path is None:
            return ()
        links: list[DependencyLink] = []
        notes: list[str] = []
        for name, lockfile_names in DEPENDENCY_DIRECTORIES:
            source = checkout / name
            destination = self.path / name
            try:
                if not source.is_dir():
                    notes.append(f"{name} is not installed in the local checkout")
                    continue
                if destination.exists():
                    continue
                lockfiles, mismatch = _identical_lockfiles(
                    self.path,
                    checkout,
                    lockfile_names,
                )
                if lockfiles:
                    destination.symlink_to(
                        source.resolve(),
                        target_is_directory=True,
                    )
                    links.append(
                        DependencyLink(
                            name=name,
                            target=str(source.resolve()),
                            lockfiles=lockfiles,
                        )
                    )
                    continue
                packages = _unchanged_packages(self.path, checkout, lockfile_names)
                linked = self._link_packages(source, destination, packages)
                if linked:
                    links.append(
                        DependencyLink(
                            name=name,
                            target=str(source.resolve()),
                            packages=linked,
                        )
                    )
                    counted = (
                        f"{linked} {name} packages resolved to the same version "
                        "are linked"
                        if linked != 1
                        else f"1 {name} package resolved to the same version is "
                        "linked"
                    )
                    notes.append(f"{mismatch}, so only the {counted}")
                else:
                    notes.append(f"no {name} linked because {mismatch}")
            except OSError as error:
                notes.append(f"no {name} linked: {error.strerror or error}")
                continue
        self.dependency_notes = tuple(notes)
        return tuple(links)

    def _link_packages(
        self,
        source: Path,
        destination: Path,
        packages: tuple[str, ...],
    ) -> int:
        """Link each named package, and report how many are readable."""

        if not packages:
            return 0
        linked = 0
        for package in packages:
            installed = source / package
            target = destination / package
            try:
                if not installed.is_dir() or target.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(installed.resolve(), target_is_directory=True)
            except OSError:
                continue
            linked += 1
        return linked

    def _cleanup_failed_setup(self) -> None:
        # Checked even when the folder is missing: a `worktree add` stopped partway
        # may have registered it already.
        if self.path is None:
            return
        if not os.path.lexists(self.path) and self.path.resolve() not in (
            _registered_workspaces(
                self.repository.path, self.workspace_root.resolve()
            )
        ):
            return
        try:
            run_cmd(
                ["git", "-C", str(self.repository.path), *_FORCE_REMOVE, str(self.path)]
            )
        except CommandError:
            self._remove_orphaned_path()

    def _remove_orphaned_path(self) -> Optional[BaseException]:
        if self.path is None:
            return None

        cleanup_error: Optional[BaseException] = None
        for _ in range(3):
            if not self.path.exists():
                break
            try:
                shutil.rmtree(self.path)
                cleanup_error = None
            except OSError as error:
                cleanup_error = error

        if self.repository.path is not None:
            problem = _unregister(self.repository.path, self.path)
            if problem is not None:
                cleanup_error = CommandError(problem)

        if self.path.exists() and cleanup_error is None:
            cleanup_error = OSError(f"temporary path still exists: {self.path}")
        return cleanup_error

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        if self.path is None:
            return
        try:
            with _checkout_lock(self.repository.path):
                run_cmd(
                    [
                        "git",
                        "-C",
                        str(self.repository.path),
                        *_FORCE_REMOVE,
                        str(self.path),
                    ],
                    timeout_seconds=120,
                )
        except CommandError as error:
            cleanup_error = self._remove_orphaned_path()
            if exc_type is None and cleanup_error is not None:
                raise WorkspaceError(
                    f"Cannot remove temporary review workspace {self.path}: {error}; "
                    f"fallback cleanup failed: {cleanup_error}"
                ) from cleanup_error
            if exc_type is None:
                return
        finally:
            self._release()
            try:
                self.workspace_root.rmdir()
            except OSError:
                pass


def review_workspace(
    repository: Repository,
    pull_request: PullRequest,
    workspace_root: Path,
) -> ReviewWorkspace:
    return ReviewWorkspace(repository, pull_request, workspace_root)
