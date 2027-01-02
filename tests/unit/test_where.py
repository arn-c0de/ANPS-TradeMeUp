"""The repository lookup tool, and the paths AGENTS.md sends people to."""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not (ROOT / ".git").exists(), reason="requires a Git checkout")

_spec = importlib.util.spec_from_file_location("where", ROOT / "scripts/dev/where.py")
where = importlib.util.module_from_spec(_spec)
sys.modules["where"] = where  # dataclasses look their module up here
_spec.loader.exec_module(where)


@pytest.mark.parametrize("term, kind, path", [
    ("build_agent", "def", "src/agents/__init__.py"),
    ("raw_news", "table", "src/models/raw_news.py"),
    ("DATABASE_URL", "env", "src/config/settings.py"),
    ("predictions:/statistics/summary", "api", "src/api/routers/predictions.py"),
    ("btn-run-full-backfill", "id", "src/gui/tabs/control/layout.py"),
    ("rate limit", "route", "AGENTS.md"),
])
def test_first_hit(term, kind, path):
    assert where.search([term], {kind})[0].path == path


def test_every_term_has_to_match():
    assert where.search(["build_agent", "no_such_term"], set(where.KINDS) - {"def", "doc"}) == []


def test_scope_limits_the_search():
    hits = where.search(["create_layout"], {"def"}, "src/gui/tabs/news.py")
    assert {hit.path for hit in hits} == {"src/gui/tabs/news.py"}


def test_paths_in_agents_md_exist():
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    paths = re.findall(r"`((?:src|scripts|config|migrations|tests|docs)/[\w./-]*)`", text)
    assert paths
    # Folders for the user's own files stay out of Git, so a fresh checkout lacks them
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert [path for path in paths if not (ROOT / path).exists() and path not in ignored] == []
