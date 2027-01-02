#!/usr/bin/env python3
"""Answer "where is X?" for this repository in one short, ranked list.

Kinds, in ranking order:

  route   rows of the task table in AGENTS.md
  table   database tables and the model class behind them
  api     FastAPI endpoints
  env     settings read from the environment
  def     functions, classes, methods and constants (Python), functions (JS, shell)
  mod     source files, by path and module docstring
  id      Dash component ids, at the line that creates or uses them
  doc     Markdown headings

All terms must match (case-insensitive regex). Without --only, each kind shows
its best three hits; name a kind to see all of them. Sources are parsed, never
imported, so this needs neither the app's dependencies nor a database. What was
found in a file is remembered until the file changes; --fresh reads all again.

Usage:
  python3 scripts/dev/where.py overlay
  python3 scripts/dev/where.py stop loss --only def,mod
  python3 scripts/dev/where.py build_agent --only def --show 1
  python3 scripts/dev/where.py refresh --only id --in src/gui/tabs/predictions/
  python3 scripts/dev/where.py DATABASE_URL --only env --json
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KINDS = ("route", "table", "api", "env", "def", "mod", "id", "doc")
SUFFIXES = {".py", ".js", ".sh", ".md"}
# Retired code would only distract; ask for it with --in archive.
SKIPPED = ("archive/",)
# What was found in each file, next to the compiled copy of this script, which Git ignores
INDEX = Path(__file__).with_name("__pycache__") / "where_index.json"

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
SHELL_FUNCTION = re.compile(r"^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\)\s*\{")
JS_FUNCTION = re.compile(r"^\s*(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function|\([^)]*\)\s*=>))")


@dataclass
class Hit:
    kind: str
    path: str
    line: int
    title: str
    text: str = ""
    end: int = 0  # last line of the definition, 0 when unknown


def repository_files(scope: str | None) -> list[str]:
    """Tracked and new files, leaving out everything Git ignores."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    files = sorted({name for name in listing.split("\0") if Path(name).suffix in SUFFIXES})
    if scope:
        target = (Path.cwd() / scope).resolve()
        if not target.exists():
            target = (ROOT / scope).resolve()
        if not target.exists():
            raise FileNotFoundError(scope)
        return [name for name in files if (ROOT / name).is_relative_to(target)]
    return [name for name in files if not name.startswith(SKIPPED)]


def first_line(text: str | None) -> str:
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((keyword.value for keyword in call.keywords if keyword.arg == name), None)


def _component_id(node: ast.AST | None) -> str | None:
    """A component id, or the "type" of a pattern-matching id."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values, strict=True):
            if _literal(key) == "type":
                return _literal(value)
    return _literal(node)


def _definitions(node: ast.AST, path: str, prefix: str = "") -> Iterator[Hit]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = prefix + child.name
            title = f"class {name}" if isinstance(child, ast.ClassDef) else f"{name}({ast.unparse(child.args)})"
            yield Hit("def", path, child.lineno, title, first_line(ast.get_docstring(child)), child.end_lineno or 0)
            yield from _definitions(child, path, f"{name}.")
        elif isinstance(child, (ast.If, ast.Try, ast.With)):
            yield from _definitions(child, path, prefix)
        elif isinstance(node, ast.Module) and isinstance(child, (ast.Assign, ast.AnnAssign)):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    yield Hit("def", path, child.lineno, target.id, "", child.end_lineno or 0)


def python_hits(path: str, source: str) -> Iterator[Hit]:
    tree = ast.parse(source)
    yield Hit("mod", path, 1, path, first_line(ast.get_docstring(tree)))
    yield from _definitions(tree, path)

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.Assign) and any(getattr(t, "id", "") == "__tablename__" for t in item.targets):
                    yield Hit("table", path, node.lineno, _literal(item.value) or "?",
                              f"{node.name}: {first_line(ast.get_docstring(node))}", node.end_lineno or 0)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if (path.startswith("src/api/") and isinstance(decorator, ast.Call)
                        and isinstance(decorator.func, ast.Attribute)
                        and decorator.func.attr in HTTP_METHODS and decorator.args):
                    yield Hit("api", path, node.lineno,
                              f"{decorator.func.attr.upper()} {Path(path).stem}:{_literal(decorator.args[0])}",
                              f"{node.name}: {first_line(ast.get_docstring(node))}", node.end_lineno or 0)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
            alias = _literal(_keyword(node.value, "alias"))
            if path == "src/config/settings.py" and alias:
                # No default is printed: one that is set locally could be a secret.
                yield Hit("env", path, node.lineno, alias, f"settings.{ast.unparse(node.target)}")
        elif isinstance(node, ast.Call) and path.startswith("src/gui/"):
            function = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if function in {"Input", "Output", "State"} and node.args:
                component, use = _component_id(node.args[0]), function
            else:
                component, use = _component_id(_keyword(node, "id")), f"created as {function}"
            if component:
                yield Hit("id", path, node.lineno, component, use)


def text_hits(path: str, source: str) -> Iterator[Hit]:
    """JavaScript, shell and Markdown, line by line."""
    suffix = Path(path).suffix
    if suffix != ".md":
        comments = (line.strip("/*# \t") for line in source.splitlines()[:8] if not line.startswith("#!"))
        yield Hit("mod", path, 1, path, next((line for line in comments if line), ""))
    fenced = False
    in_routes = False
    for number, line in enumerate(source.splitlines(), 1):
        if suffix == ".md":
            if line.lstrip().startswith("```"):
                fenced = not fenced
            elif not fenced and (heading := re.match(r"#{1,6}\s+(.*)", line)):
                in_routes = path == "AGENTS.md" and heading[1].strip() == "Task routes"
                yield Hit("doc", path, number, heading[1].strip())
            elif in_routes and line.startswith("|") and not line.startswith(("|--", "| Task")):
                task, *rest = (cell.strip() for cell in line.strip().strip("|").split("|"))
                yield Hit("route", path, number, task, " -> ".join(rest).replace("`", ""))
        elif match := (JS_FUNCTION if suffix == ".js" else SHELL_FUNCTION).match(line):
            yield Hit("def", path, number, next(group for group in match.groups() if group))


def file_hits(path: str) -> list[Hit] | None:
    """Hits of every kind in one file, or None if it cannot be read right now."""
    try:
        source = (ROOT / path).read_text(encoding="utf-8")
        return list((python_hits if path.endswith(".py") else text_hits)(path, source))
    except (FileNotFoundError, UnicodeDecodeError):  # deleted but still tracked, or binary
        return None
    except SyntaxError as error:  # e.g. a file someone is editing right now
        print(f"skipped {path}: {error}", file=sys.stderr)
        return None


def _tool_stamp() -> list[int]:
    """Changes with this script, whose next version may find other things."""
    stat = Path(__file__).stat()
    return [stat.st_mtime_ns, stat.st_size]


def load_index() -> dict[str, list]:
    """Path -> [[modification time, size], hits] as stored by the last run."""
    try:
        stored = json.loads(INDEX.read_text(encoding="utf-8"))
        return stored["files"] if stored["tool"] == _tool_stamp() else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save_index(files: dict[str, list]) -> None:
    """Best effort: several agents share the checkout, and it may be read-only."""
    temporary = INDEX.with_name(f"{INDEX.name}.{os.getpid()}")
    try:
        INDEX.parent.mkdir(exist_ok=True)
        temporary.write_text(json.dumps({"tool": _tool_stamp(), "files": files}), encoding="utf-8")
        temporary.replace(INDEX)
    except OSError:
        temporary.unlink(missing_ok=True)


def collect(kinds: set[str], scope: str | None, fresh: bool = False) -> Iterator[Hit]:
    index = {} if fresh else load_index()
    files = repository_files(scope)
    # Only a search of everything knows which files are gone
    gone = set() if scope else index.keys() - set(files)
    for path in gone:
        del index[path]
    changed = bool(gone)
    for path in files:
        if Path(path).suffix == ".md" and not kinds & {"doc", "route"}:
            continue
        try:
            stat = (ROOT / path).stat()
        except OSError:
            continue
        stamp = [stat.st_mtime_ns, stat.st_size]
        try:
            known, rows = index[path]
            hits = [Hit(row[0], path, *row[1:]) for row in rows] if known == stamp else None
        except (KeyError, TypeError, ValueError):
            hits = None
        if hits is None:
            hits = file_hits(path)
            if hits is None:
                continue
            index[path] = [stamp, [[hit.kind, hit.line, hit.title, hit.text, hit.end] for hit in hits]]
            changed = True
        for hit in hits:
            if hit.kind in kinds:
                yield hit
    if changed:
        save_index(index)


def score(hit: Hit, patterns: list[re.Pattern]) -> int | None:
    """Rank a hit, or None unless every term matches somewhere in it."""
    name = hit.title.split("(")[0].removeprefix("class ")
    total = 0
    for pattern in patterns:
        if pattern.fullmatch(name) or pattern.fullmatch(name.rsplit(".", 1)[-1]):
            total += 8
        elif pattern.search(name):
            total += 4
        elif pattern.search(hit.text):
            total += 2
        elif pattern.search(hit.path) or pattern.search(hit.title):
            total += 1
        else:
            return None
    if hit.path.startswith("tests/"):
        total -= 3
    return total


def search(terms: list[str], kinds: set[str], scope: str | None = None, per_kind: int | None = None,
           fresh: bool = False) -> list[Hit]:
    patterns = [re.compile(term, re.IGNORECASE) for term in terms]
    ranked = [(value, hit) for hit in collect(kinds, scope, fresh) if (value := score(hit, patterns)) is not None]
    ranked.sort(key=lambda item: (-item[0], KINDS.index(item[1].kind), not item[1].text.startswith("created"), item[1].path, item[1].line))
    counts: dict[str, int] = {}
    hits = []
    for _, hit in ranked:
        counts[hit.kind] = counts.get(hit.kind, 0) + 1
        if per_kind is None or counts[hit.kind] <= per_kind:
            hits.append(hit)
    return hits


def excerpt(hit: Hit, max_lines: int) -> str:
    lines = (ROOT / hit.path).read_text(encoding="utf-8").splitlines()
    end = min(hit.end or hit.line + max_lines - 1, len(lines))
    shown = min(end, hit.line + max_lines - 1)
    body = [f"{number:>5}  {lines[number - 1]}" for number in range(hit.line, shown + 1)]
    if shown < end:
        body.append(f"       ... continues to line {end}")
    return "\n".join(body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("terms", nargs="+", help="search terms (all must match; regex allowed)")
    parser.add_argument("--only", help=f"comma-separated subset of {','.join(KINDS)}")
    parser.add_argument("--in", dest="scope", metavar="PATH", help="search one file or directory")
    parser.add_argument("--limit", type=int, default=12, help="max hits (default: %(default)s)")
    parser.add_argument("--per-kind", type=int, metavar="N", help="max hits of each kind (default: 3 without --only)")
    parser.add_argument("--width", type=int, default=200, help="max characters per line (default: %(default)s)")
    parser.add_argument("--show", type=int, default=0, metavar="N", help="print the source of the first N hits")
    parser.add_argument("--max-lines", type=int, default=60, help="lines per --show excerpt (default: %(default)s)")
    parser.add_argument("--json", action="store_true", help="print hits as JSON")
    parser.add_argument("--fresh", action="store_true", help="read every file again instead of what is remembered")
    args = parser.parse_args(argv)

    kinds = {kind.strip() for kind in args.only.split(",") if kind.strip()} if args.only else set(KINDS)
    if unknown := kinds - set(KINDS):
        parser.error(f"unknown kind: {', '.join(sorted(unknown))}")
    per_kind = args.per_kind if args.per_kind is not None or args.only else 3
    try:
        hits = search(args.terms, kinds, args.scope, per_kind, args.fresh)
    except re.error as error:
        parser.error(f"invalid regex: {error}")
    except FileNotFoundError:
        parser.error(f"--in: no such file or directory: {args.scope}")

    shown = hits[:args.limit]
    if args.json:
        print(json.dumps([asdict(hit) for hit in shown], indent=2, ensure_ascii=False))
        return 0 if hits else 1
    for index, hit in enumerate(shown):
        location = f"{hit.path}:{hit.line}"
        title = "" if hit.title == hit.path else f"  {hit.title}"
        text = f" - {hit.text}" if hit.text else ""
        print(f"{hit.kind:<5} {location}{title}{text}"[:args.width])
        if index < args.show:
            print(excerpt(hit, args.max_lines))
    if not hits:
        print("no match", file=sys.stderr)
        return 1
    if len(hits) > len(shown):
        print(f"... {len(hits) - len(shown)} more; narrow with --only/--in or raise --limit", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
