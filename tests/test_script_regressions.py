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
