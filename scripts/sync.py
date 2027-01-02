#!/usr/bin/env python3
"""Share the database between several computers through a private Git repository.

Only one computer is active at a time. run.sh calls this script before a start and
after a stop, and a systemd timer of the user calls ``tick`` every ten minutes. This
script handles files and Git only; run.sh saves and restores the database. Commands
for users are in docs/setup/TWO_COMPUTERS.md.

The branch ``state`` holds one commit without history: ``state.json`` and the last
dumps. Each change replaces that commit, and Git accepts it only if nobody else
changed the branch in between (``--force-with-lease``). Of two computers that start at
the same moment, one is rejected. ``generation`` rises with every change of the active
computer, so a computer that was replaced while it was offline notices it.

Needs only the standard library and Git, because it runs outside the containers.
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = Path(os.environ.get("TRADEMEUP_SYNC_DIR") or ROOT / "data" / "sync")
CONFIG, LOCAL, REPO = DIR / "config.json", DIR / "local.json", DIR / "repo.git"
OUTBOX, INBOX = DIR / "outbox", DIR / "inbox"
ALIVE, FENCED = OUTBOX / "alive", OUTBOX / "fenced"  # shared with scripts/docker/sync-dump.sh
PIPELINE = OUTBOX / "pipeline"  # "on" or "off", also written by sync-dump.sh
# The dashboard reads it, see src/services/sync_status.py; its container sees logs/ but not DIR
STATUS = (ROOT / "logs" if DIR.resolve() == ROOT / "data" / "sync" else DIR) / "sync-status.json"
MIGRATIONS = ROOT / "migrations" / "versions"

BRANCH = "refs/heads/state"
FETCHED = "refs/sync/state"
BACKTEST = "backtest.backup"
KEEP_LATEST, KEEP_DAYS = 3, 7
ALIVE_SECONDS = 300
LATE_SECONDS = 3 * 3600
# A dump this much smaller than the last one comes from an empty or damaged database
SUSPICIOUS_SHARE = 0.25
UNIT = "trademeup-sync"


class SyncError(Exception):
    """Something the user has to know; the text is shown as it is."""


class Unreachable(SyncError):
    """The repository cannot be reached."""


class Conflict(SyncError):
    """Another computer changed the state first."""


# ----- Files -----

def load(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save(path: Path, data) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    temporary.replace(path)


def config() -> dict:
    found = load(CONFIG)
    if not found:
        raise SyncError("the sync is not set up on this computer: python3 scripts/sync.py setup NAME --remote URL")
    return found


def local() -> dict:
    return {"generation": 0, "active": False, "in_sync": False, "release_pending": False, "pushed": 0,
            "pipeline": False,
            **load(LOCAL, {})}


def update_local(**changes) -> None:
    save(LOCAL, {**local(), **changes})


def publish_status(remote: "Remote | None" = None, error: str = "") -> None:
    """Write what the dashboard shows. Without ``remote``, the last known values stay."""
    known = load(STATUS, {})
    if remote is not None:
        known = {"active": remote.active_name(), "mine": remote.is_mine(), "saved": remote.state.get("saved"),
                 "saved_by": remote.state.get("saved_by")}
    try:
        STATUS.parent.mkdir(exist_ok=True)
        save(STATUS, {**known, "name": config()["name"], "since": local()["pushed"], "checked": time.time(),
                      "error": error})
    except OSError as problem:
        say(f"could not write {STATUS}: {problem}")


def now_text() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_text(stamp: str | None) -> str:
    if not stamp:
        return "never"
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


# ----- Git -----

def git(*args: str, data: bytes | None = None, index: Path | None = None) -> bytes:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=10")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    # sudo and systemd drop the address of the SSH agent
    if not env.get("SSH_AUTH_SOCK"):
        runtime = Path(f"/run/user/{os.getuid()}")
        for name in ("keyring/ssh", "gcr/ssh", "openssh_agent"):
            if (runtime / name).exists():
                env["SSH_AUTH_SOCK"] = str(runtime / name)
                break
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO), "-c", "user.name=TradeMeUp sync", "-c", "user.email=sync@localhost",
             "-c", "commit.gpgsign=false", *args],
            input=data, stdin=subprocess.DEVNULL if data is None else None,
            capture_output=True, env=env, timeout=600,
        )
    except subprocess.TimeoutExpired:
        raise Unreachable("the sync repository does not answer") from None
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        if args[0] == "push" and ("stale info" in message or "[rejected]" in message):
            raise Conflict("another computer changed the state at the same moment - try again")
        if args[0] in ("push", "fetch", "ls-remote"):
            raise Unreachable(f"the sync repository cannot be used:\n{message}")
        raise SyncError(f"git {args[0]} failed:\n{message}")
    return result.stdout


class Remote:
    """The state of the repository as of the last fetch."""

    def __init__(self) -> None:
        self.commit = git("ls-remote", "origin", BRANCH).decode().partition("\t")[0]
        self.files: dict[str, str] = {}
        self.state: dict = {}
        if self.commit:
            git("fetch", "--quiet", "--no-tags", "origin", f"+{BRANCH}:{FETCHED}")
            self.commit = git("rev-parse", FETCHED).decode().strip()
            for line in git("ls-tree", self.commit).decode().splitlines():
                info, _, name = line.partition("\t")
                self.files[name] = info.split()[2]
            self.state = json.loads(git("cat-file", "blob", self.files["state.json"]))

    def publish(self, changes: dict, dumps: dict[str, Path] | None = None) -> None:
        """Replace the branch, unless another computer has changed it."""
        state = {**self.state, **changes, "updated": now_text()}
        files = dict(self.files)
        for name, path in (dumps or {}).items():
            files[name] = git("hash-object", "-w", "--no-filters", str(path)).decode().strip()
        kept = kept_dumps([name for name in files if name.startswith("live-")])
        files = {name: blob for name, blob in files.items() if not name.startswith("live-") or name in kept}
        files["state.json"] = git(
            "hash-object", "-w", "--stdin", data=(json.dumps(state, indent=1) + "\n").encode()).decode().strip()
        index = DIR / "index.tmp"
        index.unlink(missing_ok=True)
        try:
            listing = "".join(f"100644 {blob}\t{name}\n" for name, blob in sorted(files.items()))
            git("update-index", "--add", "--index-info", data=listing.encode(), index=index)
            tree = git("write-tree", index=index).decode().strip()
        finally:
            index.unlink(missing_ok=True)
        commit = git("commit-tree", tree, "-m", f"State of {config()['name']}").decode().strip()
        git("push", "--quiet", f"--force-with-lease={BRANCH}:{self.commit}", "origin", f"{commit}:{BRANCH}")
        git("update-ref", FETCHED, commit)
        self.commit, self.files, self.state = commit, files, state

    def is_mine(self) -> bool:
        return (self.state.get("active") or {}).get("id") == config()["id"]

    def active_name(self) -> str:
        return (self.state.get("active") or {}).get("name", "none")


def kept_dumps(names: list[str]) -> set[str]:
    """The latest dumps, and the last one of each of the latest days. The names contain the time."""
    ordered = sorted(names, reverse=True)
    days: dict[str, str] = {}
    for name in ordered:
        days.setdefault(name[5:13], name)
    return set(ordered[:KEEP_LATEST]) | set(list(days.values())[:KEEP_DAYS])


def schema_revisions() -> tuple[set[str], str | None]:
    """All migrations of this checkout and the last of them."""
    revisions, parents = set(), set()
    for path in MIGRATIONS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if found := re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)", text, re.M):
            revisions.add(found[1])
        if found := re.search(r"^down_revision\b[^=\n]*=\s*(.+)", text, re.M):
            parents.update(re.findall(r"['\"]([^'\"]+)['\"]", found[1]))
    heads = revisions - parents
    return revisions, heads.pop() if len(heads) == 1 else None


# ----- Commands for run.sh -----

def acquire(takeover: bool = False) -> str:
    """Make this computer the active one.

    Returns what run.sh has to do: ``current`` or ``restore``, followed by ``pipeline`` if the pipeline ran on
    the computer that was active before.
    """
    me, mine = config(), local()
    try:
        remote = Remote()
    except Unreachable as error:
        if mine["active"] and mine["in_sync"] and not takeover:
            say(f"{error}\nThis computer was the active one, so it starts with its own data.")
            resume = mine["release_pending"] and mine["pipeline"]
            update_local(release_pending=False)
            publish_status(error="The sync repository could not be reached")
            return "current pipeline" if resume else "current"
        raise Unreachable(f"{error}\nWithout it the latest data is missing. To start anyway with the old data of this "
                          "computer, which the next sync replaces: SYNC=off ./run.sh start") from None
    state = remote.state
    if not state:
        raise SyncError("the sync repository is still empty. On the computer that has the data, run "
                        "./run.sh sync push while TradeMeUp is running")
    if state.get("active") and not remote.is_mine() and not takeover:
        raise SyncError(
            f"TradeMeUp is active on {remote.active_name()}, last saved {local_text(state.get('saved'))}. Stop it there "
            "first.\nIf that is not possible: ./run.sh sync takeover - what was not saved there yet is then missing here.")
    if state.get("schema") and state["schema"] not in schema_revisions()[0]:
        raise SyncError("the saved database comes from a newer version of TradeMeUp - run git pull first")

    current = mine["in_sync"] and mine["generation"] == state["generation"]
    # A restart of the active computer is no change of computers and leaves the pipeline as it is
    resume = " pipeline" if state.get("pipeline") and not remote.is_mine() else ""
    if not remote.is_mine():
        generation = state["generation"] + 1
        remote.publish({"active": {"id": me["id"], "name": me["name"]}, "generation": generation})
    else:
        generation = state["generation"]
    if not current:
        clear_outbox()
    FENCED.unlink(missing_ok=True)
    update_local(generation=generation, active=True, in_sync=current, release_pending=False, pushed=time.time(),
                 warned=False, resume=bool(resume) or (not current and mine.get("resume", False)))
    publish_status(remote)
    if current:
        return "current" + resume
    say(f"loading the data of {state['saved_by']} from {local_text(state.get('saved'))}")
    shutil.rmtree(INBOX, ignore_errors=True)
    INBOX.mkdir(mode=0o700)
    for name, target in ((state["dump"], "live.backup"), (BACKTEST, BACKTEST)):
        if name in remote.files:
            (INBOX / target).write_bytes(git("cat-file", "blob", remote.files[name]))
    return "restore" + (" pipeline" if local()["resume"] else "")


def restored() -> None:
    update_local(in_sync=True, resume=False)
    shutil.rmtree(INBOX, ignore_errors=True)


def owns() -> bool:
    """Whether the database of this computer is the shared one, as far as this computer knows."""
    mine = local()
    return mine["active"] and mine["in_sync"]


def outbox(prefix: str) -> list[Path]:
    return sorted(OUTBOX.glob(f"{prefix}-*.backup"), key=lambda path: path.stat().st_mtime)


def clear_outbox() -> None:
    for path in OUTBOX.glob("*.backup"):
        path.unlink()


def push(release: bool = False, pipeline: str | None = None, force: bool = False) -> None:
    """Upload the newest dump. The first one makes this computer the active one."""
    me = config()
    if pipeline is None and PIPELINE.exists() and not local()["release_pending"]:
        pipeline = PIPELINE.read_text(encoding="utf-8").strip()
    if pipeline is not None:
        update_local(pipeline=pipeline == "on")
    if release:
        update_local(release_pending=True)
    remote = Remote()
    mine = local()
    if remote.state:
        if not remote.is_mine() or not mine["in_sync"] or mine["generation"] != remote.state["generation"]:
            FENCED.touch()
            update_local(active=False, in_sync=False, release_pending=False)
            publish_status(remote)
            raise SyncError(f"{remote.active_name()} has taken over, so the data of this computer was not uploaded. "
                            "Stop TradeMeUp here: ./run.sh stop")
        changes: dict = {}
    else:
        changes = {"generation": 1, "active": {"id": me["id"], "name": me["name"]}}
    dumps = {}
    live, backtest = outbox("trademeup"), outbox("trademeup_backtest")
    if live:
        previous = remote.state.get("dump")
        if previous in remote.files and not force:
            before = int(git("cat-file", "-s", remote.files[previous]))
            if live[-1].stat().st_size < before * SUSPICIOUS_SHARE:
                update_local(release_pending=False)
                publish_status(remote, error="The database is much smaller than before and was not uploaded")
                raise SyncError(
                    "the database is much smaller than the last saved one and was not uploaded, so this computer stays "
                    "active.\nIf that is right: ./run.sh sync push --force")
        saved = datetime.fromtimestamp(live[-1].stat().st_mtime, UTC)
        name = f"live-{saved:%Y%m%d-%H%M%S}.backup"
        dumps[name] = live[-1]
        changes |= {"dump": name, "saved": saved.strftime("%Y-%m-%dT%H:%M:%SZ"), "saved_by": me["name"],
                    "schema": schema_revisions()[1]}
    elif not remote.state:
        raise SyncError("there is no dump to upload")
    if backtest:
        dumps[BACKTEST] = backtest[-1]
    release = local()["release_pending"]
    if release:
        changes["active"] = None
    elif not dumps:
        return
    changes["pipeline"] = local()["pipeline"]
    remote.publish(changes, dumps)
    for path in live + backtest:
        path.unlink(missing_ok=True)
    update_local(generation=remote.state["generation"], active=not release, in_sync=True,
                 release_pending=False, pushed=time.time(), warned=False)
    publish_status(remote)
    git("gc", "--quiet", "--prune=now")
    say(f"saved to the sync repository{', this computer is no longer active' if release else ''}")


def diverge() -> None:
    """The stack starts without the sync. Its data is then not the shared one, unless it was before."""
    if not owns():
        update_local(active=False, in_sync=False)
        publish_status(error="Started without the sync. This data is replaced at the next normal start")


# ----- Timer -----

def is_alive() -> bool:
    try:
        return time.time() - ALIVE.stat().st_mtime < ALIVE_SECONDS
    except FileNotFoundError:
        return False


def tick() -> None:
    mine = local()
    if not owns() or not (is_alive() or mine["release_pending"] or outbox("trademeup")):
        return
    try:
        remote = Remote()
        if remote.state and remote.is_mine() and remote.state["generation"] == mine["generation"]:
            FENCED.unlink(missing_ok=True)
        if outbox("trademeup") or mine["release_pending"]:
            push()
        elif remote.state and (not remote.is_mine() or remote.state["generation"] != mine["generation"]):
            push()  # reports that another computer took over
        else:
            publish_status(remote)
    except (Unreachable, Conflict) as error:
        say(str(error))
        publish_status(error="The data could not be uploaded")
        if time.time() - mine["pushed"] > LATE_SECONDS and not mine.get("warned"):
            notify("The data has not been saved to GitLab for hours. See: python3 scripts/sync.py status")
            update_local(warned=True)
    except SyncError as error:
        notify(str(error))
        raise


def notify(text: str) -> None:
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-u", "critical", "-a", "TradeMeUp", "TradeMeUp sync", text], check=False)


# ----- Setup and status -----

def is_github(url: str) -> bool:
    """Whether the host of a Git address, as a URL or as user@host:path, belongs to GitHub."""
    found = re.match(r"(?:[a-z][a-z0-9+.-]*://)?(?:[^/]*@)?([^/:]*)", url.strip().lower())
    host = found.group(1).rstrip(".") if found else ""
    return host == "github.com" or host.endswith(".github.com")


def setup(name: str, url: str, timer: bool = True) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", name):
        raise SyncError("the name may contain letters, digits, - and _ only")
    if is_github(url):
        raise SyncError("the dumps contain the portfolio. Use a private repository of your own, not GitHub")
    for directory in (DIR, OUTBOX):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not REPO.exists():
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(REPO)], check=True)
        git("remote", "add", "origin", url)
    git("remote", "set-url", "origin", url)
    # GitLab protects the first branch against replacing, so that must not be "state".
    # The first push also creates the project, as a private one.
    if b"refs/heads/main" not in create_or_list():
        blob = git("hash-object", "-w", "--stdin", data=(
            b"# TradeMeUp data\n\nDatabase of TradeMeUp, shared between computers by `scripts/sync.py`. Private: it "
            b"contains the portfolio.\nThe data is on the branch `state`; do not change it by hand.\n"))
        tree = git("mktree", data=b"100644 blob " + blob.strip() + b"\tREADME.md\n").decode().strip()
        commit = git("commit-tree", tree, "-m", "Describe the repository").decode().strip()
        git("push", "--quiet", "origin", f"{commit}:refs/heads/main")
    save(CONFIG, {"id": (load(CONFIG) or {}).get("id") or uuid.uuid4().hex, "name": name, "remote": url})
    if not LOCAL.exists():
        save(LOCAL, local())
    if timer:
        install_timer()
    say(f"this computer is {name}")
    status()


def create_or_list() -> bytes:
    try:
        return git("ls-remote", "origin")
    except Unreachable:
        return b""  # the project may not exist yet; if it is something else, the push reports it


def install_timer() -> None:
    units = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve()).replace("%", "%%")
    (units / f"{UNIT}.service").write_text(
        "[Unit]\nDescription=Save the TradeMeUp database to the sync repository\n\n"
        f"[Service]\nType=oneshot\nExecStart=/usr/bin/env python3 \"{script}\" tick\n", encoding="utf-8")
    (units / f"{UNIT}.timer").write_text(
        "[Unit]\nDescription=Sync of TradeMeUp\n\n[Timer]\nOnStartupSec=2min\nOnUnitActiveSec=10min\n\n"
        "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    for command in (["daemon-reload"], ["enable", "--now", f"{UNIT}.timer"]):
        subprocess.run(["systemctl", "--user", *command], check=True)


def status(short: bool = False) -> None:
    me, mine = config(), local()
    if short:
        remote = Remote()
        active = f"{remote.active_name()}{' (this computer)' if remote.is_mine() else ''}"
        print(f"Active: {active}, last saved {local_text(remote.state.get('saved'))}" if remote.state else "No data saved yet")
        return
    print(f"this computer  {me['name']}")
    print(f"repository     {me['remote']}")
    if mine["release_pending"]:
        print("waiting        the last data is not uploaded yet; the timer tries again")
    remote = Remote()
    if not remote.state:
        print("state          empty - run ./run.sh sync push on the computer that has the data")
        return
    print(f"active         {remote.active_name()}{' (this computer)' if remote.is_mine() else ''}")
    print(f"last saved     {local_text(remote.state.get('saved'))} by {remote.state.get('saved_by')}")
    print(f"pipeline       {'ran' if remote.state.get('pipeline') else 'did not run'} at the last save")
    print(f"kept dumps     {sum(name.startswith('live-') for name in remote.files)}")


def say(text: str) -> None:
    print(text, file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Share the database between computers. See docs/setup/TWO_COMPUTERS.md.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("setup", help="set up this computer")
    command.add_argument("name")
    command.add_argument("--remote", required=True)
    command.add_argument("--no-timer", action="store_true")
    command = commands.add_parser("status", help="which computer is active, and the last saved state")
    command.add_argument("--short", action="store_true", help="one line")
    commands.add_parser("tick", help="called by the timer")
    command = commands.add_parser("acquire", help="called by run.sh")
    command.add_argument("--takeover", action="store_true")
    command = commands.add_parser("push", help="called by run.sh")
    command.add_argument("--release", action="store_true")
    command.add_argument("--pipeline", choices=("on", "off"), help="whether the pipeline runs")
    command.add_argument("--force", action="store_true", help="also if the database is much smaller than before")
    for name in ("restored", "owns", "diverge"):
        commands.add_parser(name, help="called by run.sh")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "setup":
            setup(args.name, args.remote, not args.no_timer)
            return 0
        config()
        with open(DIR / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.command == "acquire":
                print(acquire(args.takeover))
            elif args.command == "push":
                push(args.release, args.pipeline, args.force)
            elif args.command == "status":
                status(args.short)
            elif args.command == "owns":
                return 0 if owns() else 1
            else:
                {"tick": tick, "restored": restored, "diverge": diverge}[args.command]()
    except SyncError as error:
        say(f"sync: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
