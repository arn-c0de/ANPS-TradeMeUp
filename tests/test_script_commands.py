"""Commands that menus, wrappers and hints name must exist, and do what they say."""

import contextlib
import re
import subprocess
from pathlib import Path

import pytest

from scripts import backfill_all_agents, run_ingestion
from scripts.backfills import run_backfill_all

ROOT = Path(__file__).resolve().parents[1]
COMMAND = re.compile(r"python3? (scripts[/\\\\][\w/\\\\]+\.py)((?: --[a-z][\w-]*(?: [\w!\"$.]+)?)*)")


def _commands():
    for folder, pattern in (("scripts", "**/*.sh"), ("scripts", "**/*.bat"), ("tests/checks", "*.py")):
        for path in sorted((ROOT / folder).glob(pattern)):
            for script, options in COMMAND.findall(path.read_text(encoding="utf-8")):
                yield pytest.param(script.replace("\\", "/"), re.findall(r"--[a-z][\w-]*", options),
                                   id=f"{path.name}: {script}{options}")


@pytest.mark.parametrize("script, options", list(_commands()))
def test_named_command_exists(script, options):
    source = (ROOT / script).read_text(encoding="utf-8")
    assert [option for option in options if option not in source] == []


@pytest.mark.parametrize("launcher", ["run_pipeline.sh", "run_pipeline.bat"])
def test_full_and_continuous_mode_run_all_agents(launcher):
    """They ran only the first four agents, so no prediction was ever made."""
    source = (ROOT / "scripts/runtime" / launcher).read_text(encoding="utf-8")
    assert source.count("run_mvp_pipeline.py --limit") == 2
    assert "run_full_pipeline" not in source


@pytest.mark.parametrize("number", run_ingestion.BATCH_AGENTS)
def test_every_single_agent_can_be_built(monkeypatch, number):
    """The regime agent needs a session and failed without one."""
    built = []
    agent_class = run_ingestion.BATCH_AGENTS[number]
    monkeypatch.setattr(agent_class, "process_batch", lambda self, limit=1: built.append(type(self)) or {})
    monkeypatch.setattr(run_ingestion, "exclusive_pipeline_work", contextlib.nullcontext)
    run_ingestion.run_agent(number)
    assert built == [agent_class]


def test_short_backfill_skips_three_phases_and_reports_failures(monkeypatch):
    def fail(args, work):
        assert args.skip_quality and args.skip_content and args.skip_facts
        assert not (args.skip_entities or args.skip_surprises or args.skip_impact or args.skip_predictions)
        assert args.batch_size == 7
        raise RuntimeError("phase failed")

    monkeypatch.setattr(backfill_all_agents, "exclusive_pipeline_work", contextlib.nullcontext)
    monkeypatch.setattr(backfill_all_agents, "_run_backfill", fail)
    with pytest.raises(RuntimeError, match="phase failed"):
        run_backfill_all.main(["--batch-size", "7"])


def test_menu_script_is_valid_shell():
    subprocess.run(["bash", "-n", str(ROOT / "scripts/runtime/run_pipeline.sh")], check=True)
