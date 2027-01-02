"""Helpers for tables."""
import dash_bootstrap_components as dbc


def _titles(head) -> list:
    """Texts of the headers; a header that sorts holds a button with its text and an icon."""
    titles = []
    for cell in head.children.children:
        content = getattr(cell.children, "children", cell.children)
        titles.append(content[0] if isinstance(content, list) else content)
    return titles


def _add_class(component, name: str) -> None:
    component.className = f"{getattr(component, 'className', None) or ''} {name}".strip()


def hide_on_phones(table: dbc.Table, *headers: str) -> dbc.Table:
    """Leave out the columns with these headers on phones, so that the others fit there."""
    head, body = table.children
    titles = _titles(head)
    columns = [titles.index(header) for header in headers]
    for row in [head.children, *body.children]:
        for column in columns:
            _add_class(row.children[column], "cell-secondary")
    return table


def stack_on_phones(table: dbc.Table, name: str, actions: str | None = None) -> dbc.Table:
    """Show each row in two lines on phones: name and buttons above, the figures below.

    Call it after the columns that phones leave out are marked.
    """
    head, body = table.children
    titles = _titles(head)
    first_line = {titles.index(name): "cell-title"}
    if actions is not None:
        first_line[titles.index(actions)] = "cell-actions"
    for row in [head.children, *body.children]:
        for column, class_name in first_line.items():
            _add_class(row.children[column], class_name)
    figures = sum("cell-secondary" not in (getattr(cell, "className", None) or "").split()
                  for cell in head.children.children) - len(first_line)
    _add_class(table, "stacked-table")
    table.style = {**(getattr(table, "style", None) or {}), "--figures": figures}
    return table
