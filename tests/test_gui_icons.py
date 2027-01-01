"""The dashboard uses SVG icons from icons.css and no emojis."""

import re
from pathlib import Path

from src.gui.utils.icons import _EMOJI_RE, strip_emoji

GUI = Path(__file__).resolve().parents[1] / "src" / "gui"
ICON_CALL = re.compile(r"""\b(?:icon|icon_text|metric_card)\(\s*["']([a-z0-9-]+)["']""")


def test_every_used_icon_is_defined():
    css = (GUI / "assets" / "icons.css").read_text(encoding="utf-8")
    defined = set(re.findall(r"^\.icon-([a-z0-9-]+) \{", css, re.M))
    used = {name for path in GUI.rglob("*.py")
            for name in ICON_CALL.findall(path.read_text(encoding="utf-8"))}
    assert used
    assert used <= defined


def test_gui_sources_contain_no_emojis():
    found = {}
    for path in GUI.rglob("*"):
        if path.suffix in {".py", ".js", ".css"}:
            emojis = set(_EMOJI_RE.findall(path.read_text(encoding="utf-8")))
            if emojis:
                found[path.name] = emojis
    assert not found


def test_strip_emoji_removes_terminal_colors_and_keeps_text():
    assert strip_emoji("\x1b[35m\u2705 Größe 5 → 6\x1b[0m").strip() == "Größe 5 → 6"
