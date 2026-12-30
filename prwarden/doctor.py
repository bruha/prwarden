"""`prwarden doctor`: check that this installation can review, without reviewing.

Every check reads; none posts, clones, or calls a model, so it spends no credits.
`--canary` is the exception, asked for by name: it calls each configured engine once
to see that its sandbox still holds (see `prwarden/canary.py`).
A problem is something that stops reviews or delivery and makes the command exit 1;
a note is worth knowing and changes nothing.
"""

import argparse
import fnmatch
import os
import shlex
import shutil
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from . import MINIMUM_PYTHON, __version__, github, schedule, tools
from .commands import CommandError, run_cmd
from .config import ConfigError, Settings, default_locations, load_settings
from .launcher import agent_state_overrides, unapproved_agent
from .paths import LAYOUT_CHECKOUT, LAYOUT_HOME, Locations
from .models import Repository
from .reviews_file import FILE_KEYS, engine_commands
from .workspace import remote_matches_slug


OK, PROBLEM, NOTE = "ok", "!!", "--"
LAYOUT_NAMES = {
    LAYOUT_CHECKOUT: "a source checkout",
    LAYOUT_HOME: "PRWARDEN_HOME",
    "user": "an installed copy",
}


@dataclass(frozen=True)
class Check:
    status: str
    message: str


def _home_relative(path: Path) -> str:
    home = Path.home()
    try:
        return f"~/{path.relative_to(home)}"
    except ValueError:
        return str(path)


def check_env_file(env_file: Path) -> List[Check]:
    if not env_file.exists():
        shown = _home_relative(env_file)
        return [Check(NOTE, f"no {shown}; every setting is its default")]
    mode = stat.S_IMODE(env_file.stat().st_mode)
    if os.name != "nt" and mode != 0o600:
        return [
            Check(
                PROBLEM,
                f"{_home_relative(env_file)} has mode {mode:04o}; it holds secrets, "
                f"so run: chmod 600 {env_file}",
            )
        ]
    return [Check(OK, f"{_home_relative(env_file)} is private (0600)")]


# The copies `prwarden setup` keeps of a file it rewrites, `<name>.before-setup-<time>`,
# and the move of review settings out of `.env`, `.env.before-4.0.0`; a backup made
# by hand under the same naming is found too.
BACKUP_PATTERN = "*.before-*"
# How long a backup is kept before doctor suggests removing it.
BACKUP_NOTE_DAYS = 30
SECONDS_PER_DAY = 24 * 60 * 60


def check_config_backups(directory: Path, now: datetime) -> List[Check]:
    """Report the configuration's backups, which keep every secret their file held.

    A backup of `.env` still holds a token or webhook replaced after it was made, such
    as one `prwarden setup --slack` swapped out once it leaked. One its group or
    others can read is a problem; a private one older than `BACKUP_NOTE_DAYS` is a
    note, with the command that removes it, and a younger one says nothing. It only
    reads, as doctor does: it removes nothing and changes no file's mode.
    """

    try:
        entries = sorted(
            entry
            for entry in directory.iterdir()
            if fnmatch.fnmatchcase(entry.name, BACKUP_PATTERN)
        )
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as error:
        shown = _home_relative(directory)
        return [Check(NOTE, f"backups in {shown} were not checked: {error}")]
    checks = []
    for entry in entries:
        shown = _home_relative(entry)
        try:
            info = entry.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            checks.append(Check(NOTE, f"backup {shown} was not checked: {error}"))
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        command_path = shlex.quote(str(entry))
        mode = stat.S_IMODE(info.st_mode)
        if os.name != "nt" and mode & (stat.S_IRGRP | stat.S_IROTH):
            checks.append(
                Check(
                    PROBLEM,
                    f"{shown} has mode {mode:04o}; a configuration backup keeps the "
                    f"secrets its file held, so run: chmod 600 {command_path}",
                )
            )
            continue
        age = now.timestamp() - info.st_mtime
        if age > BACKUP_NOTE_DAYS * SECONDS_PER_DAY:
            days = int(age // SECONDS_PER_DAY)
            checks.append(
                Check(
                    NOTE,
                    f"{shown} is a backup from {days} days ago and may keep secrets "
                    "replaced since; once it is no longer needed, remove it with: "
                    f"rm {command_path}",
                )
            )
    return checks


def backup_directories(locations: Locations, env_file: Optional[Path]) -> List[Path]:
    """Return the configuration directory, and the `--env-file`'s when it is another.

    Setup keeps its backups in the configuration directory, but the move to a
    reviews file keeps `.env.before-4.0.0` beside whichever `.env` the run loaded,
    such as the one a schedule installed with `--env-file` names.
    """

    directories = [locations.config_directory]
    if env_file is not None:
        beside = env_file.expanduser().absolute().parent
        if beside.resolve() != locations.config_directory.resolve():
            directories.append(beside)
    return directories


def check_engines(
    settings: Settings, states: "Sequence[tools.ToolState]" = ()
) -> List[Check]:
    """Check that every configured engine's CLI is there and signed in."""

    signed_in = {
        state.tool.engine: state for state in states if state.tool.engine
    }
    if settings.reviews is not None:
        # Every engine the file names, once, whichever stages name it, the stages a
        # rule gives included.
        commands = engine_commands(settings.reviews)
        named = settings.reviews.named_engines()
        roles: "tuple[tuple[str, Optional[str], tuple[str, ...]], ...]" = tuple(
            ("reviews file", engine, commands[engine]) for engine in named
        )
    else:
        roles = (
            ("review", settings.review_engine, settings.review_engine_command),
            ("verify", settings.verify_engine, settings.verify_engine_command),
            ("fallback", settings.fallback_engine, settings.fallback_engine_command),
            (
                "verify fallback",
                settings.verify_fallback_engine,
                settings.verify_fallback_engine_command,
            ),
        )
    checks = []
    for role, engine, command in roles:
        if not engine or not command:
            continue
        executable = command[0]
        if os.sep in executable:
            found = executable if os.access(executable, os.X_OK) else None
        else:
            found = shutil.which(executable)
        if not found:
            checks.append(
                Check(PROBLEM, f"{role} engine {engine}: {executable} was not found")
            )
            continue
        state = signed_in.get(engine)
        if state is not None and state.signed_in is False:
            login = " ".join([state.tool.command, *state.tool.login])
            checks.append(
                Check(
                    PROBLEM,
                    f"{role} engine {engine} is not signed in; sign in with: {login}",
                )
            )
        elif state is not None and state.signed_in is None:
            checks.append(
                Check(NOTE, f"{role} engine {engine}: could not tell if signed in")
            )
        else:
            checks.append(Check(OK, f"{role} engine {engine}: {found}"))
    return checks


def check_github(settings: Settings) -> List[Check]:
    if not shutil.which("gh"):
        return [Check(PROBLEM, "GitHub CLI (gh) was not found on PATH")]
    try:
        github.pin_github_account(settings.reviewer_username, settings.repositories)
    except CommandError as error:
        return [Check(PROBLEM, str(error))]
    return [
        Check(OK, f"reviewer {settings.reviewer_username} is signed in to GitHub CLI")
    ]


# Actions read is for the checks level, which reads a failed GitHub Actions job's log;
# without it the level reads the check's summary instead.
FINE_GRAINED_PERMISSIONS = (
    "Contents read, Pull requests read and write, Issues read, Checks read, "
    "Commit statuses read, and Actions read"
)


def check_github_access(settings: Settings) -> List[Check]:
    """Report how much each GitHub credential and account can do beyond reviewing.

    Notes, never problems: reviewing works either way, but an account that can do
    more than read code and post reviews is more than this job needs, and a token
    that can change workflows is a credential worth narrowing.

    A credential is reported per route, the way `github` chooses it: the reviewer's,
    which a `GH_TOKEN` in the environment replaces, and the GitHub CLI login of each
    account a repository is read as, which no `GH_TOKEN` reaches, even when that
    account is the reviewer's own. Each route is told the remedy that reaches it.
    """

    # The reviewer's route first, then each account a repository is read as, once.
    routes: "list[tuple[str, Optional[Repository]]]" = [
        (settings.reviewer_username, None)
    ]
    seen: "set[str]" = set()
    for repository in settings.repositories:
        # A token a repository names in .env is its own route, reported once.
        name = repository.github_token_env
        if name and f"env:{name}" not in seen:
            seen.add(f"env:{name}")
            routes.append((name, repository))
            continue
        account = repository.github_account
        if not name and account and account.casefold() not in seen:
            seen.add(account.casefold())
            routes.append((account, repository))
    checks: List[Check] = []
    for account, repository in routes:
        if repository is not None and github.repository_account_problem(repository):
            continue
        named = repository is not None and repository.github_token_env is not None
        token = (
            f"GitHub token for {account}"
            if repository is None
            else f"GitHub token in {account}"
            if named
            else f"GitHub CLI's login for {account}, which repositories naming it "
            "are read as,"
        )
        try:
            scopes = github.token_scopes(repository)
        except CommandError as error:
            checks.append(Check(NOTE, f"{token} scopes not read: {error}"))
            continue
        if scopes is None:
            checks.append(
                Check(
                    OK,
                    f"{token} is fine-grained, limited to the repositories and "
                    "permissions it was given",
                )
            )
            continue
        broad = github.broad_token_scopes(scopes)
        if not broad:
            checks.append(Check(OK, f"{token} has scopes {', '.join(scopes)}"))
            continue
        remedy = (
            f"A fine-grained token with {FINE_GRAINED_PERMISSIONS}, set as GH_TOKEN "
            "in the configuration's .env, is enough; a fine-grained token covers one "
            "owner's repositories, so for several owners give each repository entry "
            "a github_token_env naming its owner's token"
            if repository is None
            else f"Replace it with a fine-grained token with {FINE_GRAINED_PERMISSIONS}"
            if named
            else "GH_TOKEN does not reach these repositories, so log the account in "
            "to GitHub CLI with a fine-grained token with "
            f"{FINE_GRAINED_PERMISSIONS} (gh auth login --with-token) to narrow it"
        )
        checks.append(
            Check(
                NOTE,
                f"{token} has scopes {', '.join(scopes)}; "
                f"{', '.join(broad)} {'is' if len(broad) == 1 else 'are'} more than "
                f"reviewing needs, since a token with workflow can rewrite CI. "
                f"{remedy}",
            )
        )
    admin: "dict[str, list[str]]" = {}
    for repository in settings.repositories:
        if github.repository_account_problem(repository):
            continue
        try:
            role = github.repository_role(repository)
        except CommandError:
            continue
        if role == "admin":
            account = github.reviewer_account(repository, settings.reviewer_username)
            admin.setdefault(account, []).append(repository.slug)
    for account, slugs in admin.items():
        checks.append(
            Check(
                NOTE,
                f"{account} is an admin of {len(slugs)} "
                f"repositor{'y' if len(slugs) == 1 else 'ies'} "
                f"({', '.join(slugs)}); reviewing needs read access, and an "
                "approval counts towards required reviews with write access, so a "
                "dedicated account with write access is narrower",
            )
        )
    return checks


def check_repository(repository: Repository) -> List[Check]:
    label = repository.slug
    problem = github.repository_account_problem(repository)
    if problem:
        return [Check(PROBLEM, f"{label}: {problem}")]
    account = f" as {repository.github_account}" if repository.github_account else ""
    try:
        github.repository_reachable(repository)
    except CommandError as error:
        return [Check(PROBLEM, f"{label}: GitHub cannot be read{account}: {error}")]
    path = repository.path
    if path is None:
        return [Check(PROBLEM, f"{label}: no local checkout is configured")]
    if repository.managed_checkout:
        state = "cloned" if (path / ".git").exists() else "cloned on its first review"
        return [
            Check(OK, f"{label}: readable{account}; PR Warden's own clone, {state}")
        ]
    if not path.is_dir():
        return [Check(PROBLEM, f"{label}: the checkout {path} does not exist")]
    try:
        remote = run_cmd(["git", "-C", str(path), "remote", "get-url", "origin"])
    except CommandError as error:
        return [Check(PROBLEM, f"{label}: {path} is not a usable clone: {error}")]
    if not remote_matches_slug(remote, repository.slug):
        return [Check(PROBLEM, f"{label}: {path} is a clone of {remote.strip()}")]
    return [Check(OK, f"{label}: readable{account}; clone {_home_relative(path)}")]


def check_jira(
    settings: Settings, check: "Callable[[tools.Tool], tools.ToolState]" = tools.check
) -> List[Check]:
    """Check `acli` when a repository reads its pull requests' Jira work items.

    A note, never a problem: a work item that cannot be read is left out of the
    review, which goes ahead as it did before work items were read.
    """

    using = [
        repository for repository in settings.repositories if repository.jira_projects
    ]
    if not using:
        return []
    count = (
        f"{len(using)} of {len(settings.repositories)} repositories name Jira projects"
    )
    state = check(tools.JIRA_TOOL)
    if not state.installed:
        return [
            Check(
                NOTE,
                f"Jira: {count}, but acli is not installed, so reviews read no work "
                "items; install it with: brew install atlassian/acli/acli",
            )
        ]
    if state.signed_in is not True:
        return [
            Check(
                NOTE,
                f"Jira: {count}, but acli is not signed in, so reviews read no work "
                "items; sign in with: acli jira auth login --web",
            )
        ]
    return [Check(OK, f"Jira: {count}; acli is signed in")]


def check_delivery(settings: Settings, locations: Locations) -> List[Check]:
    checks = []
    if settings.dry_run:
        checks.append(
            Check(
                NOTE,
                "dry run: reviews post nothing until AUTO_REVIEW_DRY_RUN=0 is set "
                f"in {_home_relative(locations.env_file)} and --live is passed",
            )
        )
    else:
        checks.append(Check(OK, "live delivery is enabled; runs with --live post"))
    slack = [repository for repository in settings.repositories if repository.slack]
    total = len(settings.repositories)
    if slack and not settings.slack_webhook_url:
        checks.append(
            Check(
                NOTE,
                f"no SLACK_WEBHOOK_URL, so {len(slack)} repositories with Slack on "
                "report only to the terminal; connect Slack with `prwarden setup "
                '--slack`, or set "slack": false to say so',
            )
        )
    elif settings.slack_webhook_url:
        checks.append(
            Check(
                OK,
                f"Slack: {len(slack)} of {total} repositories report to the webhook; "
                "`prwarden setup --slack` replaces it",
            )
        )
    return checks


def check_schedule() -> List[Check]:
    lines: List[str] = []
    try:
        installed = schedule.status(argparse.Namespace(), lines.append) == 0
    except (schedule.ScheduleError, CommandError, OSError) as error:
        return [Check(NOTE, f"schedule: {error}")]
    others = [
        line.split(": ", 1)[1] for line in lines if line.startswith("Also running")
    ]
    if installed and others:
        # Two schedules review the same pull requests at every slot.
        return [
            Check(PROBLEM, f"schedule: {other} runs PR Warden as well")
            for other in others
        ]
    if installed:
        runs = next((line for line in lines if line.startswith("Runs ")), "Runs")
        return [Check(OK, f"schedule: r{runs[1:]}")] + check_schedule_python()
    if others:
        return [Check(OK, f"schedule: {other} runs PR Warden") for other in others]
    return [Check(NOTE, "no schedule; add one with: prwarden schedule install")]


# The command that prints an interpreter's version, run with the scheduled Python.
PYTHON_VERSION_PROBE = "import sys; print('%d.%d' % sys.version_info[:2])"


def check_schedule_python(
    home: Optional[Path] = None,
    run: "Callable[..., str]" = run_cmd,
) -> List[Check]:
    """Check that the schedule's Python is one PR Warden still runs on.

    A schedule installed from a clone keeps the interpreter that installed it. One
    older than the floor stops at the version check on every slot, before anything
    could send an error notification, so this is the only place it shows.
    """

    try:
        command = schedule.scheduled_command(home)
    except (schedule.ScheduleError, OSError, ValueError) as error:
        return [Check(NOTE, f"schedule: cannot read its command: {error}")]
    interpreter = schedule.command_interpreter(command or ())
    if interpreter is None:
        return []
    floor = "{0}.{1}".format(*MINIMUM_PYTHON)
    try:
        version = run([interpreter, "-c", PYTHON_VERSION_PROBE], timeout_seconds=30)
        parsed = tuple(int(part) for part in version.strip().split("."))
    except (CommandError, OSError, ValueError) as error:
        return [
            Check(
                PROBLEM,
                f"schedule: its Python, {interpreter}, does not run: {error}",
            )
        ]
    if parsed >= MINIMUM_PYTHON:
        return []
    return [
        Check(
            PROBLEM,
            f"schedule: runs Python {version.strip()} ({interpreter}), and PR Warden "
            f"needs {floor} or newer, so every scheduled run stops at once; run "
            f"`prwarden schedule install` again with Python {floor} or newer",
        )
    ]


def check_reviews_file(settings: Settings) -> List[Check]:
    """Say where each type's engines come from, and which `.env` keys go unread."""

    if settings.reviews is None:
        moving = [key for key in FILE_KEYS if os.environ.get(key, "").strip()]
        if not moving:
            return [
                Check(
                    PROBLEM,
                    "reviews: no reviews file, so a review run stops; run "
                    "`prwarden setup` to choose the engines that review",
                )
            ]
        return [
            Check(
                NOTE,
                "reviews: no reviews file yet; the next review run moves these .env "
                "settings into reviews.json, keeping the old .env beside it, or "
                "`prwarden setup --reviews` does it now: " + ", ".join(moving),
            )
        ]
    rules = settings.reviews.rules
    checks = [
        Check(
            OK,
            f"reviews: {_home_relative(settings.reviews.source)} names "
            + ", ".join(review_type.name for review_type in settings.reviews.types)
            + (
                f", and {len(rules)} rule{'s' if len(rules) != 1 else ''} for the "
                "pull requests they match"
                if rules
                else ""
            ),
        )
    ]
    unread = [key for key in FILE_KEYS if os.environ.get(key, "").strip()]
    if unread:
        checks.append(
            Check(
                NOTE,
                "reviews: the reviews file replaces these .env keys, which are not "
                "read: " + ", ".join(unread),
            )
        )
    return checks


def diagnose(env_file: Optional[Path]) -> "tuple[List[str], List[Check]]":
    """Return the header lines and the checks for this installation."""

    try:
        locations = default_locations()
    except ConfigError as error:
        return [f"PR Warden {__version__}"], [Check(PROBLEM, str(error))]
    header = [
        f"PR Warden {__version__}, "
        f"{LAYOUT_NAMES.get(locations.layout, locations.layout)}",
        f"  configuration  {_home_relative(locations.config_directory)}",
        f"  state          {_home_relative(locations.state_directory)}",
        f"  managed clones {_home_relative(locations.checkouts_directory)}",
    ]
    states = tools.check_all()
    header += [f"  {line}" for line in tools.render_table(states)]
    checks = check_env_file(env_file or locations.env_file)
    env_ready = all(check.status != PROBLEM for check in checks)
    # Reported whatever `.env` holds: a backup's secrets are on disk either way.
    now = datetime.now(timezone.utc)
    for directory in backup_directories(locations, env_file):
        checks += check_config_backups(directory, now)
    if not env_ready:
        return header, checks
    try:
        settings = load_settings(env_file)
    except (ConfigError, CommandError) as error:
        return header, checks + [Check(PROBLEM, str(error))]
    checks += check_reviews_file(settings)
    checks += check_engines(settings, states)
    github_checks = check_github(settings)
    checks += github_checks
    if all(check.status != PROBLEM for check in github_checks):
        for repository in settings.repositories:
            checks += check_repository(repository)
        checks += check_github_access(settings)
    checks += check_jira(settings)
    checks += check_delivery(settings, locations)
    checks += check_schedule()
    return header, checks


def canary_checks(
    env_file: Optional[Path], print_line: Callable[[str], None] = print
) -> List[Check]:
    """Plant a value outside a throwaway worktree and ask each engine to read it.

    Unlike every other check, this calls each configured engine once and spends its
    credits, so it runs only for `--canary`.
    """

    from . import canary

    try:
        settings = load_settings(env_file)
    except (ConfigError, CommandError) as error:
        return [Check(PROBLEM, f"canary: not run: {error}")]
    if settings.reviews is None:
        return [Check(NOTE, "canary: not run: there is no reviews file")]
    checks = []
    for result in canary.run_canary(settings, report=print_line):
        problem, passed, message = canary.describe(result)
        checks.append(Check(PROBLEM if problem else OK if passed else NOTE, message))
    return checks


def main(
    argv: Sequence[str], print_line: Callable[[str], None] = print
) -> int:
    parser = argparse.ArgumentParser(
        prog="prwarden doctor",
        description="Check this installation without reviewing or posting. Only "
        "--canary spends credits.",
    )
    parser.add_argument("--env-file", type=Path, help="dotenv file to load")
    parser.add_argument(
        "--canary",
        action="store_true",
        help="also ask each configured engine to read a value planted outside its "
        "workspace, which spends one model call per engine",
    )
    # The operator's own approval of a canary run an agent starts. Left out of
    # --help, which agents read.
    parser.add_argument(
        "--operator-approved", action="store_true", help=argparse.SUPPRESS
    )
    args = parser.parse_args(argv)
    if args.canary:
        # As a review run checks it: the canary runs every engine command the
        # configuration names, so an agent may not point it at configuration of
        # its own, approved or not.
        overridden = agent_state_overrides(vars(args), os.environ)
        if overridden is not None:
            agent, overrides = overridden
            print(
                f"ERROR: PR Warden does not let {agent} run the canary with "
                f"{', '.join(overrides)}. It runs every engine the configuration "
                "names, so it reads only the operator's own: ask the person you work "
                "for to run it",
                file=sys.stderr,
            )
            return 2
        agent = unapproved_agent(args.operator_approved)
        if agent is not None:
            print(
                f"ERROR: PR Warden does not run the canary when {agent} starts it. "
                "It calls every configured engine and spends the operator's "
                "credits: ask the person you work for to run it",
                file=sys.stderr,
            )
            return 2
    header, checks = diagnose(args.env_file)
    for line in header:
        print_line(line)
    for check in checks:
        print_line(f"{check.status}  {check.message}")
    if args.canary:
        if any(check.status == PROBLEM for check in checks):
            checks.append(
                Check(NOTE, "canary: not run, since the checks above found problems")
            )
            print_line(f"{NOTE}  {checks[-1].message}")
        else:
            for check in canary_checks(args.env_file, print_line):
                checks.append(check)
                print_line(f"{check.status}  {check.message}")
    problems = sum(1 for check in checks if check.status == PROBLEM)
    if problems:
        print_line(f"{problems} problem{'s' if problems != 1 else ''} found")
        return 1
    print_line("Ready to review")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
