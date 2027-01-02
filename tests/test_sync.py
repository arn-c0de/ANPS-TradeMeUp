"""Sharing the database between computers: scripts/sync.py with a local Git repository, and run.sh with a Docker stub."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(
    not (ROOT / "run.sh").exists() or not shutil.which("git"), reason="needs run.sh and git")


class Computer:
    def __init__(self, base: Path, name: str):
        self.name, self.directory = name, base / name
        self.remote = base / "remote.git"
        self.sync("setup", name, "--remote", str(self.remote), "--no-timer")

    def run(self, *command, ok=True, **extra_env) -> str:
        env = {**os.environ, "TRADEMEUP_SYNC_DIR": str(self.directory), **extra_env}
        for name in ("SUDO_UID", "COMPOSE_PROFILES", "SYNC"):
            if name not in extra_env:
                env.pop(name, None)
        result = subprocess.run([str(part) for part in command], env=env, capture_output=True, text=True, timeout=60)
        assert (result.returncode == 0) is ok, result.stdout + result.stderr
        return result.stdout + result.stderr

    def sync(self, *arguments, ok=True) -> str:
        return self.run(sys.executable, ROOT / "scripts/sync.py", *arguments, ok=ok)

    def dump(self, text: str, name: str = "trademeup-1.backup") -> None:
        (self.directory / "outbox" / name).write_text(text)

    def inbox(self, name: str = "live.backup") -> str:
        return (self.directory / "inbox" / name).read_text()

    @property
    def local(self) -> dict:
        return json.loads((self.directory / "local.json").read_text())


@pytest.fixture
def computers(tmp_path):
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", tmp_path / "remote.git"], check=True)
    desktop, laptop = Computer(tmp_path, "desktop"), Computer(tmp_path, "laptop")
    desktop.dump("first")
    desktop.dump("tests", "trademeup_backtest-1.backup")
    desktop.sync("push")
    return desktop, laptop


def test_the_data_moves_with_the_active_computer(computers):
    desktop, laptop = computers
    assert "active on desktop" in laptop.sync("acquire", ok=False)
    desktop.dump("second")
    desktop.sync("push", "--release")
    desktop.sync("owns", ok=False)

    assert laptop.sync("acquire").startswith("restore\n")
    assert laptop.inbox() == "second" and laptop.inbox("backtest.backup") == "tests"
    laptop.sync("owns", ok=False)  # not before it is restored
    laptop.sync("restored")
    laptop.sync("owns")
    assert "active on laptop" in desktop.sync("acquire", ok=False)

    laptop.dump("third")
    laptop.sync("push", "--release")
    assert desktop.sync("acquire").startswith("restore\n")
    assert desktop.inbox() == "third"


def test_nothing_is_loaded_if_nobody_else_was_active(computers):
    desktop, _ = computers
    assert desktop.sync("acquire") == "current\n"
    desktop.dump("second")
    desktop.sync("push", "--release")
    assert desktop.sync("acquire") == "current\n"


def test_an_interrupted_restore_is_repeated(computers):
    desktop, laptop = computers
    desktop.sync("push", "--release")
    laptop.sync("acquire")
    assert laptop.sync("acquire").startswith("restore\n")
    laptop.dump("half restored")
    laptop.sync("push", ok=False)


def test_a_replaced_computer_cannot_overwrite_the_data(computers):
    desktop, laptop = computers
    laptop.sync("acquire", "--takeover")
    laptop.sync("restored")
    desktop.dump("old")
    assert "laptop has taken over" in desktop.run(
        sys.executable, ROOT / "scripts/sync.py", "tick", ok=False, PATH="/usr/bin-without-notify:" + git_only(desktop))
    assert (desktop.directory / "outbox/fenced").exists()
    laptop.sync("push", "--release")
    assert desktop.sync("acquire").startswith("restore\n")
    assert desktop.inbox() == "first"
    assert not (desktop.directory / "outbox/fenced").exists() and not list(desktop.directory.glob("outbox/*.backup"))


def git_only(computer: Computer) -> str:
    """A PATH without notify-send, so that the test shows no message on the desktop."""
    directory = computer.directory / "bin"
    directory.mkdir(exist_ok=True)
    for name in ("git", "sh"):
        (directory / name).symlink_to(shutil.which(name))
    return str(directory)


def test_offline_only_the_active_computer_starts_and_hands_over_later(computers):
    desktop, laptop = computers
    moved = desktop.remote.rename(desktop.remote.with_name("away.git"))
    assert desktop.sync("acquire").startswith("current\n")
    assert "SYNC=off" in laptop.sync("acquire", ok=False)
    desktop.dump("offline")
    desktop.sync("push", "--release", ok=False)
    moved.rename(desktop.remote)
    desktop.sync("tick")
    laptop.sync("acquire")
    assert laptop.inbox() == "offline"


def test_of_two_changes_at_the_same_moment_one_is_rejected(computers, monkeypatch):
    desktop, _ = computers
    from scripts import sync
    for name, path in {"DIR": "", "CONFIG": "config.json", "LOCAL": "local.json", "REPO": "repo.git"}.items():
        monkeypatch.setattr(sync, name, desktop.directory / path)
    first, second = sync.Remote(), sync.Remote()
    first.publish({"generation": 5})
    with pytest.raises(sync.Conflict):
        second.publish({"generation": 6})
    assert sync.Remote().state["generation"] == 5


def test_a_newer_schema_is_not_loaded(computers, monkeypatch):
    desktop, laptop = computers
    from scripts import sync
    for name, path in {"DIR": "", "CONFIG": "config.json", "LOCAL": "local.json", "REPO": "repo.git"}.items():
        monkeypatch.setattr(sync, name, desktop.directory / path)
    remote = sync.Remote()
    revisions, head = sync.schema_revisions()
    assert head in revisions and remote.state["schema"] == head
    remote.publish({"schema": "unknown", "active": None})
    assert "git pull" in laptop.sync("acquire", ok=False)
    assert not laptop.local["active"]


def test_an_almost_empty_database_does_not_replace_the_data(computers):
    desktop, laptop = computers
    desktop.dump("x" * 1000)
    desktop.sync("push")
    desktop.dump("empty")
    assert "--force" in desktop.sync("push", "--release", ok=False)
    desktop.sync("owns")
    assert "active on desktop" in laptop.sync("acquire", ok=False)
    desktop.sync("push", "--release", "--force")
    laptop.sync("acquire")
    assert laptop.inbox() == "empty"


@pytest.mark.parametrize(("active", "offered", "missing"), [("none", "start", "takeover"), ("desktop", "takeover", "start")])
def test_the_desktop_icon_offers_what_is_possible(tmp_path, active, offered, missing):
    """The dialog, with a fake zenity that notes its arguments."""
    project = tmp_path / "project"
    (project / "scripts/desktop").mkdir(parents=True)
    (project / "data/sync").mkdir(parents=True)
    (project / "data/sync/config.json").write_text("{}")
    shutil.copy(ROOT / "scripts/desktop/launcher.sh", project / "scripts/desktop")
    (project / "scripts/sync.py").write_text(f"print('Active: {active}, last saved today')")
    (tmp_path / "zenity").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/shown"\nexit 1\n')
    (tmp_path / "zenity").chmod(0o755)
    subprocess.run(["bash", project / "scripts/desktop/launcher.sh"], timeout=20,
                   env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GUI_PORT": "1"})
    shown = (tmp_path / "shown").read_text().splitlines()
    assert offered in shown and missing not in shown


def test_old_dumps_are_removed():
    from scripts.sync import kept_dumps
    names = [f"live-202701{day:02}-{hour:02}0000.backup" for day in range(1, 11) for hour in (8, 12, 18, 20)]
    kept = sorted(kept_dumps(names), reverse=True)
    assert kept[:3] == ["live-20270110-200000.backup", "live-20270110-180000.backup", "live-20270110-120000.backup"]
    assert kept[3:] == [f"live-202701{day:02}-200000.backup" for day in range(9, 3, -1)]


def test_github_is_refused(tmp_path):
    env = {**os.environ, "TRADEMEUP_SYNC_DIR": str(tmp_path / "x")}
    result = subprocess.run([sys.executable, ROOT / "scripts/sync.py", "setup", "a", "--remote",
                             "git@github.com:a/b.git", "--no-timer"], env=env, capture_output=True, text=True)
    assert result.returncode == 1 and "portfolio" in result.stderr


@pytest.mark.parametrize("url, refused", [
    ("git@github.com:a/b.git", True),
    ("github.com:a/b.git", True),
    ("https://GitHub.com/a/b", True),
    ("https://user:token@www.github.com:443/a/b", True),
    ("ssh://git@ssh.github.com:443/a/b.git", True),
    ("https://github.com./a/b", True),
    ("git@gitlab.home:mirrors/github.com/b.git", False),
    ("https://gitlab.home/github.com/b.git", False),
    ("https://notgithub.com/a/b", False),
    ("https://github.com.home/a/b", False),
    ("/srv/github.com/b.git", False),
])
def test_only_the_host_decides_what_is_github(url, refused):
    from scripts.sync import is_github
    assert is_github(url) is refused


@pytest.fixture
def docker(tmp_path):
    """A docker command that notes its calls and answers like a running stack."""
    directory = tmp_path / "docker-bin"
    directory.mkdir()
    (directory / "docker").write_text(
        f'#!/bin/sh\necho "$*" | head -1 >> "{tmp_path}/calls"\ncase "$*" in\n'
        '  "compose ps --status"*) echo id ;;\n'
        '  *pg_dump*) echo "dump$DUMP" ;;\n'
        f'  *_incoming*) cat >> "{tmp_path}/restored" ;;\n'
        '  *pg_restore*) cat >/dev/null ;;\n'
        '  *classid*) echo "${PIPELINE:-off}" ;;\n'
        '  *pg_locks*) echo f ;;\n'
        '  *_backtest*) echo 1 ;;\n'
        'esac\n')
    (directory / "docker").chmod(0o755)
    return {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}", "BACKUP_DIR": str(tmp_path / "backups"),
            "TRADEMEUP_CERT_DIR": str(tmp_path / "certs")}


def test_run_sh_saves_at_a_stop_and_loads_at_a_start(computers, docker, tmp_path):
    desktop, laptop = computers
    calls = tmp_path / "calls"
    desktop.run("bash", ROOT / "run.sh", "stop", **docker, DUMP="A")
    steps = calls.read_text()
    assert steps.index("stop proxy gui worker") < steps.index("pg_dump") < steps.index("compose down")

    calls.write_text("")
    laptop.run("bash", ROOT / "run.sh", "start", **docker, DUMP="old")
    steps = calls.read_text()
    assert (tmp_path / "restored").read_text() == "dumpA\ndumpA\n"  # live and backtest
    assert steps.index("compose down") < steps.index("pg_dump") < steps.index("compose up -d --wait --wait-timeout 180\n")
    assert [path.read_text() for path in (tmp_path / "backups").iterdir()] == ["dumpold\n"]
    laptop.sync("owns")

    calls.write_text("")
    assert "active on laptop" in desktop.run("bash", ROOT / "run.sh", "start", **docker, ok=False)
    assert "compose up" not in calls.read_text()
    desktop.run("bash", ROOT / "run.sh", "sync", "takeover", **docker)
    desktop.sync("owns")


def test_restart_stays_active_and_sync_off_is_replaced_later(computers, docker):
    desktop, laptop = computers
    desktop.run("bash", ROOT / "run.sh", "restart", **docker)
    assert "active on desktop" in laptop.sync("acquire", ok=False)
    laptop.run("bash", ROOT / "run.sh", "start", **docker, SYNC="off")
    laptop.sync("owns", ok=False)


def test_the_pipeline_continues_on_the_next_computer(computers, docker, tmp_path):
    desktop, laptop = computers
    calls = tmp_path / "calls"
    desktop.run("bash", ROOT / "run.sh", "stop", **docker, PIPELINE="on")
    calls.write_text("")
    assert "continues here" in laptop.run("bash", ROOT / "run.sh", "start", **docker)
    assert "not running" not in laptop.run("bash", ROOT / "run.sh", "start", **docker, COMPOSE_PROFILES="worker")
    # A restart of the active computer leaves the pipeline as it is
    assert "continues here" not in laptop.run("bash", ROOT / "run.sh", "restart", **docker)
    laptop.run("bash", ROOT / "run.sh", "stop", **docker, PIPELINE="off")
    assert "continues here" not in desktop.run("bash", ROOT / "run.sh", "start", **docker)


def test_after_a_crash_the_hourly_note_tells_whether_the_pipeline_ran(computers):
    desktop, laptop = computers
    (desktop.directory / "outbox/pipeline").write_text("on\n")
    desktop.dump("hourly")
    desktop.sync("tick")
    assert laptop.sync("acquire", "--takeover").startswith("restore pipeline\n")
    assert laptop.sync("acquire").startswith("restore pipeline\n")  # the first restore was interrupted


def test_the_short_status_names_the_active_computer(computers):
    desktop, laptop = computers
    assert desktop.sync("status", "--short").startswith("Active: desktop (this computer), last saved 20")
    assert laptop.sync("status", "--short").startswith("Active: desktop, last saved 20")


def test_the_dashboard_shows_the_state_of_the_sync(computers, monkeypatch, tmp_path):
    import time

    from src.gui.utils.sync_pill import sync_pill
    from src.services import sync_status

    desktop, laptop = computers
    monkeypatch.setattr(sync_status, "STATUS_FILE", tmp_path / "missing.json")
    assert sync_pill(sync_status.read_sync_status()) is None

    monkeypatch.setattr(sync_status, "STATUS_FILE", desktop.directory / "sync-status.json")
    status = sync_status.read_sync_status()
    assert (status.name, status.saved_by, status.problem) == ("desktop", "desktop", "")
    assert "desktop active · Saved" in str(sync_pill(status))
    assert "timer" in sync_status.read_sync_status(time.time() + 3600).problem

    laptop.sync("acquire", "--takeover")
    desktop.dump("old")
    desktop.sync("push", ok=False)
    status = sync_status.read_sync_status()
    assert "laptop has taken over" in status.problem and "text-danger" in str(sync_pill(status))


def test_the_settings_file_is_closed_for_other_users(tmp_path):
    from tests.test_logic_fixes_operations import _STUBS, _shell

    (tmp_path / ".env").write_text("KEY=x")
    (tmp_path / ".env").chmod(0o777)
    result = _shell("protect_env_file", _STUBS + f"ROOT_DIR={tmp_path}; warn() {{ echo warn; }}")
    assert result.returncode == 0 and "warn" not in result.stdout
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600


def test_a_fresh_clone_gets_its_log_directory(tmp_path):
    from tests.test_logic_fixes_operations import _STUBS, _shell

    assert _shell("ensure_mounted_directories", _STUBS + f"ROOT_DIR={tmp_path}").returncode == 0
    assert (tmp_path / "logs").is_dir() and (tmp_path / "models").is_dir()
