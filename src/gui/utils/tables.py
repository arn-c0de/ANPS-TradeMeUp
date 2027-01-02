"""Helpers for tables."""
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

# Dash asks every mounted component on every state change, so long tables slow down the whole page
PAGE_SIZE = 50


def page_buttons(pages_id: str) -> html.Div:
    """Buttons below a table for its pages, hidden while there is only one.

    The callback of the table takes ``active_page`` as an input. The one that counts
    the rows writes :func:`page_count` to ``page_outputs()``.
    """
    return html.Div(dbc.Pagination(
        id=pages_id, active_page=1, max_value=1, fully_expanded=False, previous_next=True, size="sm",
    ), id=f"{pages_id}-area", hidden=True, className="table-pages")


def page_outputs(pages_id: str) -> list[Output]:
    return [Output(pages_id, "max_value"), Output(f"{pages_id}-area", "hidden")]


def page_count(total: int) -> tuple[int, bool]:
    """Number of pages, and whether to hide the buttons."""
    pages = max(1, -(-total // PAGE_SIZE))
    return pages, pages == 1


def page_offset(page: int | None) -> int:
    """Number of rows before a page."""
    return (max(page or 1, 1) - 1) * PAGE_SIZE


def register_pages(app, pages_id: str, table_id: str, filters: list[Input]) -> None:
    """Go to the first page with other filters, and to the last one if rows disappeared."""
    app.clientside_callback(
        "function(...values) { return values.pop() === 1 ? window.dash_clientside.no_update : 1; }",
        Output(pages_id, "active_page"), *filters, State(pages_id, "active_page"), prevent_initial_call=True,
    )
    # Not an output: the table would wait for the count every time
    app.clientside_callback(
        f"""function(pages, page) {{
            if (page > pages) {{ window.dash_clientside.set_props({pages_id!r}, {{active_page: pages}}); }}
        }}""",
        Input(pages_id, "max_value"), State(pages_id, "active_page"), prevent_initial_call=True,
    )
    app.clientside_callback(
        f"function(page) {{ const table = document.getElementById({table_id!r}); if (table) {{ table.scrollTop = 0; }} }}",
        Input(pages_id, "active_page"), prevent_initial_call=True,
    )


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


def result_table(headers: list[str], rows: list[html.Tr], *secondary: str) -> html.Div:
    """Small table that scrolls sideways; phones leave out the columns named in ``secondary``."""
    table = dbc.Table([html.Thead(html.Tr([html.Th(header) for header in headers])), html.Tbody(rows)],
                      size="sm", hover=True, className="mb-0")
    return html.Div(hide_on_phones(table, *secondary), className="table-responsive")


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
