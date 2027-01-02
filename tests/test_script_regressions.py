"""Regression tests for the operational scripts. Docker is replaced by a stub."""

import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("bash"), reason="needs a POSIX bash"
)


@pytest.mark.parametrize(("encoding", "message"), [
    ("utf-8", "DOCTYPE is not permitted"),
    ("utf-16-le", "report must be UTF-8"),
])
def test_junit_reader_rejects_doctype(tmp_path, encoding, message):
    report, details = tmp_path / "report.xml", tmp_path / "details.txt"
    report.write_text('<?xml version="1.0"?><!DOCTYPE testsuites><testsuites/>', encoding=encoding)
    result = subprocess.run(
        [sys.executable, ROOT / "scripts/lib/junit_report.py", report, details],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2
    assert message in result.stderr
    assert not details.exists()


def test_service_typo_does_not_stop_everything(tmp_path):
    docker = tmp_path / "docker"
    calls = tmp_path / "calls"
    docker.write_text(f'#!/bin/sh\n[ "$2" = version ] || echo "$*" >> "{calls}"\n')
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    script = ROOT / "scripts/docker/manage-containers.sh"

    typo = subprocess.run(["bash", script, "stop", "giu"], env=env, capture_output=True, text=True)
    assert typo.returncode == 1
    assert not calls.exists()

    subprocess.run(["bash", script, "stop", "gui"], env=env, check=True, capture_output=True)
    assert calls.read_text().split() == ["compose", "stop", "gui"]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_watch_mode_notices_a_second_edit(tmp_path):
    source = (ROOT / "scripts/docker/rebuild-on-change.sh").read_text(encoding="utf-8")
    function = re.search(r"^changes_signature\(\) \{.*?^\}", source, re.M | re.S).group()

    def run(command):
        return subprocess.run(
            ["bash", "-c", command], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout

    def signature():
        return run(f"INCLUDE_UNTRACKED=1\n{function}\nchanges_signature")

    (tmp_path / "a.py").write_text("1")
    run("git init -q && git add a.py && "
        "git -c user.name=t -c user.email=t@example.com commit -q -m t")
    (tmp_path / "a.py").write_text("2")
    first = signature()
    assert signature() == first
    (tmp_path / "a.py").write_text("3")
    second = signature()
    assert second != first
    (tmp_path / "new.py").write_text("1")
    third = signature()
    (tmp_path / "new.py").write_text("2")
    assert len({second, third, signature()}) == 3


needs_run_sh = pytest.mark.skipif(
    not (ROOT / "run.sh").exists(), reason="run.sh is not part of the image"
)


def run_control_script(tmp_path, command, **extra_env):
    """Run run.sh with a docker stub and return its result and the docker calls."""
    docker = tmp_path / "docker"
    calls = tmp_path / "calls"
    calls.write_text("")
    docker.write_text(
        f'#!/bin/sh\necho "$* [$COMPOSE_PROFILES]" >> "{calls}"\n'
        'case "$*" in\n'
        '  "compose build"*) exit "${BUILD_STATUS:-0}" ;;\n'
        '  "compose ps --status"*) echo id ;;\n'
        '  *pg_locks*) echo "${BACKTEST:-f}" ;;\n'
        '  "compose --profile worker ps"*) echo "${WORKER:-}" ;;\n'
        'esac\n'
    )
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "TRADEMEUP_CERT_DIR": str(tmp_path / "certs"), **extra_env}
    result = subprocess.run(["bash", ROOT / "run.sh", command], env=env,
                            capture_output=True, text=True, timeout=30)
    steps = [step for line in calls.read_text().splitlines()
             for step in ("build", "down", "up", "exec")
             if line.startswith(f"compose {step}") and "pg_locks" not in line]
    return result, steps, calls.read_text()


@needs_run_sh
@pytest.mark.parametrize(("command", "expected"), [
    ("start", ["build", "up", "exec"]),
    ("restart", ["build", "down", "up", "exec"]),
    ("rebuild", ["down", "build", "up", "exec"]),
    ("full", ["down", "build", "up", "exec"]),
    ("stop", ["down"]),
    ("maintain", ["exec"]),
])
def test_control_script_updates_and_maintains(tmp_path, command, expected):
    result, steps, calls = run_control_script(tmp_path, command)
    assert result.returncode == 0, result.stderr
    assert steps == expected
    assert ("maintain.sh" in calls) == ("exec" in expected)


@needs_run_sh
@pytest.mark.parametrize("command", ["start", "restart", "rebuild", "full", "stop"])
def test_a_running_worker_is_included(tmp_path, command):
    for worker, profile in (("id", "[worker]"), ("", "[]")):
        _, _, calls = run_control_script(tmp_path, command, WORKER=worker, COMPOSE_PROFILES="")
        lines = [line for line in calls.splitlines()
                 if line.startswith(("compose build", "compose up", "compose down"))]
        assert lines
        assert all(line.endswith(profile) for line in lines)


@needs_run_sh
@pytest.mark.parametrize(("dump", "restore_status", "kept"), [
    ("echo content", 0, True),
    ("echo content; exit 1", 0, False),
    (":", 0, False),
    ("echo content", 1, False),  # not readable
])
def test_a_backup_is_only_kept_if_it_is_complete(tmp_path, dump, restore_status, kept):
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '  "compose ps"*) echo id ;;\n'
        f'  *pg_dump*) {dump} ;;\n'
        f'  *pg_restore*) cat >/dev/null; exit {restore_status} ;;\n'
        'esac\n'
    )
    docker.chmod(0o755)
    date = tmp_path / "date"
    date.write_text("#!/bin/sh\necho 20270102-140000\n", encoding="utf-8")
    date.chmod(0o755)
    backups = tmp_path / "backups"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "BACKUP_DIR": str(backups)}
    env.pop("SUDO_UID", None)
    result = subprocess.run(["bash", ROOT / "run.sh", "backup"], env=env,
                            capture_output=True, text=True, timeout=30)
    assert (result.returncode == 0) is kept, result.stderr
    if kept:
        second = subprocess.run(["bash", ROOT / "run.sh", "backup"], env=env,
                                capture_output=True, text=True, timeout=30)
        assert second.returncode == 0, second.stderr
    files = list(backups.iterdir())
    assert [file.read_text() for file in files] == (["content\n"] * 2 if kept else [])
    assert all(file.suffix == ".backup" and file.stat().st_mode & 0o077 == 0 for file in files)


def test_restore_rejects_plain_sql_before_touching_postgres(tmp_path):
    psql = tmp_path / "psql"
    marker = tmp_path / "psql-used"
    psql.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    psql.chmod(0o755)
    restore = tmp_path / "pg_restore"
    restore.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    restore.chmod(0o755)
    (tmp_path / "old.sql").write_text("SELECT 1;\n", encoding="utf-8")
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}

    result = subprocess.run(
        ["bash", ROOT / "scripts/db/setup_postgresql_from_backup.sh", "old.sql"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2
    assert "--allow-plain-sql" in result.stderr
    assert not marker.exists()


@pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell")
def test_windows_backup_prunes_only_matching_backups_after_publication(tmp_path):
    backups = tmp_path / "backups [private]"
    backups.mkdir()
    expired = backups / "fixture.db_backup_20200101_010203.dump"
    unrelated = backups / "fixtureXdb_backup_20200101_010203.dump"
    export = backups / "keep.sql"
    for file in (expired, unrelated, export):
        file.write_text("expired", encoding="utf-8")
        old = time.time() - 31 * 86400
        os.utime(file, (old, old))
    dump = tmp_path / "pg_dump"
    dump.write_text(
        '#!/bin/sh\n'
        '[ -z "${PGHOSTADDR+x}" ] && [ -z "${PGSERVICE+x}" ] && [ -z "${PGPASSWORD+x}" ] || exit 1\n'
        'while [ "$1" != --file ]; do shift; done\n'
        'printf fixture > "$2"\n',
        encoding="utf-8",
    )
    restore = tmp_path / "pg_restore"
    restore.write_text('#!/bin/sh\nexit "$FIXTURE_RESTORE_STATUS"\n', encoding="utf-8")
    for tool in (dump, restore):
        tool.chmod(0o700)

    cmd = [
        "pwsh", "-NoProfile", "-NonInteractive", "-File", ROOT / "scripts/pg_backup.ps1",
        "-Host", "localhost", "-DbName", "fixture.db", "-OutDir", backups, "-Compress",
    ]
    env = {**os.environ, "PG_BIN": str(tmp_path), "PGHOSTADDR": "192.0.2.1",
           "PGSERVICE": "wrong-service", "PGPASSWORD": "test-only"}
    rejected = subprocess.run(cmd, env={**env, "FIXTURE_RESTORE_STATUS": "1"}, capture_output=True, timeout=30)
    assert rejected.returncode != 0
    assert b"could not be read in full" in rejected.stderr
    assert set(backups.iterdir()) == {expired, unrelated, export}

    completed = subprocess.run(cmd, env={**env, "FIXTURE_RESTORE_STATUS": "0"}, capture_output=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    archive_path, = backups.glob("fixture.db_backup_*.zip")
    assert set(backups.iterdir()) == {unrelated, export, archive_path}
    assert archive_path.stat().st_mode & 0o077 == 0
    with zipfile.ZipFile(archive_path) as archive:
        entry, = archive.namelist()
        assert archive.read(entry) == b"fixture"


@needs_run_sh
def test_backtest_passes_its_arguments_to_the_container(tmp_path):
    result, steps, calls = run_control_script(tmp_path, "backtest")
    assert result.returncode == 0, result.stderr
    call = next(line for line in calls.splitlines() if line.startswith("compose run"))
    assert steps == []
    assert "--rm --no-deps" in call and ":/app/src:ro" in call
    assert "gui python scripts/backtest.py" in call


@needs_run_sh
@pytest.mark.parametrize("command", ["start", "stop", "restart", "rebuild"])
def test_a_running_backtest_is_not_aborted(tmp_path, command):
    result, steps, _ = run_control_script(tmp_path, command, BACKTEST="t")
    assert result.returncode == 1 and steps == []
    assert f"FORCE=1 ./run.sh {command}" in result.stderr
    result, steps, _ = run_control_script(tmp_path, command, BACKTEST="t", FORCE="1")
    assert result.returncode == 0 and steps


@needs_run_sh
def test_start_tells_whether_the_pipeline_runs(tmp_path):
    for worker, running in (("id", True), ("", False)):
        result, _, _ = run_control_script(tmp_path, "restart", WORKER=worker, COMPOSE_PROFILES="")
        assert result.returncode == 0, result.stderr
        assert ("Start Auto" in result.stdout) is not running


@needs_run_sh
def test_start_works_without_a_new_build(tmp_path):
    result, steps, _ = run_control_script(tmp_path, "start", BUILD_STATUS="1")
    assert result.returncode == 0, result.stderr
    assert steps == ["build", "up", "exec"]
    assert "existing images" in result.stdout


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_certificates_are_valid_private_and_renewed_only_when_needed(tmp_path):
    directory = tmp_path / "certs"
    authority, server = directory / "ca/ca.crt", directory / "server/tls.crt"

    def create():
        subprocess.run(["bash", ROOT / "scripts/docker/make-certificates.sh"], check=True, capture_output=True,
                       env={**os.environ, "TRADEMEUP_CERT_DIR": str(directory)})
        return authority.read_bytes(), server.read_bytes()

    first = create()
    assert create() == first
    for name in (["-verify_hostname", "localhost"], ["-verify_ip", "127.0.0.1"]):
        subprocess.run(["openssl", "verify", "-CAfile", authority, *name, server], check=True, capture_output=True)
    for key in ("ca/ca.key", "server/tls.key"):
        assert (directory / key).stat().st_mode & 0o077 == 0

    (directory / "server/names").write_text("IP:192.168.0.99")  # the address of the computer changed
    second = create()
    assert second[0] == first[0] and second[1] != first[1]


@pytest.mark.skipif(not shutil.which("flock"), reason="needs flock")
def test_maintenance_trains_only_when_needed(tmp_path):
    python = tmp_path / "python"
    calls = tmp_path / "calls"
    python.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n')
    python.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "MODEL_PATH": str(tmp_path)}

    def scripts(*args):
        calls.write_text("")
        subprocess.run(["sh", ROOT / "scripts/docker/maintain.sh", *args], env=env, check=True,
                       capture_output=True)
        return [Path(line.split()[0]).stem for line in calls.read_text().splitlines()]

    both = ["train_prediction_model", "backfill_prediction_performance"]
    assert scripts() == both
    for horizon in ("1d", "5d"):
        (tmp_path / f"xgboost_v1.0_{horizon}.ubj").write_text("model")
    assert scripts() == both  # the 20-day model is still missing
    (tmp_path / "xgboost_v1.0_20d.ubj").write_text("model")
    assert scripts() == both[1:]
    assert scripts("--force") == both


def test_only_useful_models_replace_the_heuristic():
    from scripts.train_prediction_model import is_useful

    metrics = {"train_samples": 160, "test_samples": 40, "accuracy": 0.5, "majority_baseline": 0.4}
    assert is_useful(metrics, 200)
    assert not is_useful(metrics, 201)
    assert not is_useful({**metrics, "accuracy": 0.4}, 200)
    assert not is_useful({"train_samples": 300, "test_samples": 0}, 200)
    # A lead of two samples out of 40 is chance
    assert not is_useful({**metrics, "accuracy": 0.45}, 200)
