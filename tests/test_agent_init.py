"""Every agent can be built and reports its statistics, also with an empty database."""
import importlib
import inspect
import pkgutil

import pytest

import src.agents
from src.agents import build_agent
from src.models.database import SessionLocal

AGENTS = sorted({
    cls for module in pkgutil.iter_modules(src.agents.__path__)
    for _, cls in inspect.getmembers(importlib.import_module(f"src.agents.{module.name}"), inspect.isclass)
    if cls.__module__ == f"src.agents.{module.name}" and hasattr(cls, "get_statistics")
}, key=lambda cls: cls.__name__)


def test_all_agents_are_found():
    assert len(AGENTS) >= 16


@pytest.mark.requires_database
@pytest.mark.parametrize("agent_class", AGENTS, ids=lambda cls: cls.__name__)
def test_an_agent_starts_and_reports_statistics(agent_class):
    with SessionLocal() as db:
        assert isinstance(build_agent(agent_class, db).get_statistics(), dict)
