"""Regression tests for the operational scripts. Docker is replaced by a stub."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("bash"), reason="needs a POSIX bash"
)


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
        '  "compose --profile worker ps"*) echo "${WORKER:-}" ;;\n'
        'esac\n'
    )
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", **extra_env}
    result = subprocess.run(["bash", ROOT / "run.sh", command], env=env,
                            capture_output=True, text=True, timeout=30)
    steps = [step for line in calls.read_text().splitlines()
             for step in ("build", "down", "up", "exec")
             if line.startswith(f"compose {step}")]
    return result, steps, calls.read_text()


@needs_run_sh
@pytest.mark.parametrize(("command", "expected"), [
    ("start", ["build", "up", "exec"]),
    ("restart", ["build", "down", "up", "exec"]),
    ("rebuild", ["down", "build", "up", "exec"]),
    ("stop", ["down"]),
    ("maintain", ["exec"]),
])
def test_control_script_updates_and_maintains(tmp_path, command, expected):
    result, steps, calls = run_control_script(tmp_path, command)
    assert result.returncode == 0, result.stderr
    assert steps == expected
    assert ("maintain.sh" in calls) == ("exec" in expected)


@needs_run_sh
@pytest.mark.parametrize("command", ["start", "restart", "rebuild", "stop"])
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
    backups = tmp_path / "backups"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "BACKUP_DIR": str(backups)}
    env.pop("SUDO_UID", None)
    result = subprocess.run(["bash", ROOT / "run.sh", "backup"], env=env,
                            capture_output=True, text=True, timeout=30)
    files = list(backups.iterdir())
    assert (result.returncode == 0) is kept, result.stderr
    assert [file.read_text() for file in files] == (["content\n"] if kept else [])
    assert all(file.suffix == ".backup" and file.stat().st_mode & 0o077 == 0 for file in files)


@needs_run_sh
def test_start_works_without_a_new_build(tmp_path):
    result, steps, _ = run_control_script(tmp_path, "start", BUILD_STATUS="1")
    assert result.returncode == 0, result.stderr
    assert steps == ["build", "up", "exec"]
    assert "existing images" in result.stdout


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
