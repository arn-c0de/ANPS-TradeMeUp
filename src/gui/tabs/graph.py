"""Graph tab: companies, news and how they are connected, in 3D.

The data comes from src/services/relationship_graph.py. Everything that only
changes the view (layers, colors, timeline, highlighting) happens in the browser,
in assets/relationship_graph.js.
"""
import dash
import dash_bootstrap_components as dbc
from dash import ALL, ClientsideFunction, Input, Output, State, ctx, dcc, html

from src.gui.tabs.charts.callbacks.tab_management import open_chart
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.ticks import tab_tick
from src.gui.utils.time_format import format_time_ago, local_time
from src.models.database import get_scoped_session, utc_now
from src.services.relationship_graph import articles_of, build_graph, find_path, spread_shock
from src.utils.cache import cached_query
from src.utils.news_relations import RELATION_TYPES
from src.utils.urls import public_web_link

GRAPH_TTL = 120  # seconds
MIN_MOOD_ARTICLES = 3

DAYS_OPTIONS = [{"label": label, "value": days} for label, days in
                (("Last 24 hours", 1), ("Last 3 days", 3), ("Last 7 days", 7),
                 ("Last 30 days", 30), ("Last 90 days", 90))]

EVENT_OPTIONS = [{"label": label, "value": value} for value, label in {
    "earnings": "Earnings", "m_and_a": "Takeovers", "regulation": "Regulation", "macro": "Economy",
    "crisis": "Crisis", "product": "Products", "personnel": "Personnel", "legal": "Legal",
    "guidance": "Guidance", "other": "Other",
}.items()]

LAYER_OPTIONS = [{"label": label, "value": value} for value, label in {
    "news": "Shared news", "relation": "Stated relations", "correlation": "Price correlation",
    "sector": "Sectors", "topic": "Topics", "article": "Articles", "etf": "Funds",
}.items()]
DEFAULT_LAYERS = ["news", "relation", "sector", "topic"]

COLOR_OPTIONS = [{"label": label, "value": value} for value, label in
                 {"sentiment": "News sentiment", "group": "Connected groups", "kind": "Kind"}.items()]

MAX_CONNECTIONS = 12

# Relations read from their other end; the remaining ones are mutual
PASSIVE = {"supplies": "is supplied by", "acquires": "is acquired by", "sues": "is sued by",
           "invests_in": "has as investor", "affects": "is affected by"}


@cached_query(key_prefix="graph", ttl=GRAPH_TTL)
def load_graph(days: int, events: list[str]) -> dict:
    with get_scoped_session() as db:
        return build_graph(db, days, events)


def _filter(label: str, control, width: int, phone: int = 6):
    return dbc.Col([html.Label(label, className="form-label small text-muted mb-1"), control], md=width, xs=phone)


def create_layout():
    """Create the graph tab layout."""
    return dbc.Container([
        dcc.Store(id="graph-data"),
        dcc.Store(id="graph-loaded"),  # when; spares the panel from sending all data back
        dcc.Store(id="graph-selected"),
        dcc.Store(id="graph-shock"),
        dcc.Store(id="graph-path"),
        dbc.Card([
            dbc.CardHeader([
                html.H5(icon_text("waypoints", "Relationship graph"), className="mb-0"),
                html.Div([
                    html.Span(id="graph-regime", className="small text-muted"),
                    html.Span(id="graph-count", className="small text-muted"),
                    dbc.Switch(id="graph-flat", label="2D", value=False, persistence=True, persistence_type="local"),
                    dbc.Button(icon_text("crosshair", "Fit view"), id="graph-fit", size="sm", color="secondary", outline=True),
                    dbc.Button(icon("image-down"), id="graph-image", size="sm", color="secondary", outline=True,
                               title="Save as image"),
                    dbc.Button(icon_text("refresh-cw", "Refresh"), id="graph-refresh", size="sm", color="secondary", outline=True),
                ], className="card-tools"),
            ]),
            dbc.CardBody([
                dbc.Row([
                    _filter("Find", dcc.Dropdown(id="graph-search", placeholder="Company, sector or topic"), 3),
                    _filter("News of the", dcc.Dropdown(id="graph-days", options=DAYS_OPTIONS, value=7, clearable=False, persistence=True, persistence_type="local"), 2),
                    _filter("Events", dcc.Dropdown(id="graph-events", options=EVENT_OPTIONS, multi=True, placeholder="All"), 3),
                    _filter("Sector", dcc.Dropdown(id="graph-sector", placeholder="All"), 2),
                    _filter("Color", dcc.Dropdown(id="graph-color", options=COLOR_OPTIONS, value="sentiment", clearable=False, persistence=True, persistence_type="local"), 2),
                ]),
                dbc.Row([
                    _filter("Show", dbc.Checklist(id="graph-layers", options=LAYER_OPTIONS, value=DEFAULT_LAYERS, inline=True, persistence=True, persistence_type="local"), 7, phone=12),
                    _filter("Minimum strength", dcc.Slider(
                        id="graph-strength", min=0, max=0.9, step=0.05, value=0.25,
                        marks={0: "0", 0.5: "0.5", 0.9: "0.9"}, persistence=True, persistence_type="local"), 3),
                    _filter("Around the selection", dcc.Dropdown(
                        id="graph-focus", value=0, clearable=False,
                        options=[{"label": "Everything", "value": 0}, {"label": "1 step", "value": 1},
                                 {"label": "2 steps", "value": 2}]), 2),
                ], className="mt-2"),
            ], className="filter-bar"),
            html.Div([
                html.Div([
                    html.Div(id="graph-canvas", className="graph-canvas"),
                    html.Div("Loading the graph...", id="graph-message", className="graph-message", role="status"),
                    html.Details([html.Summary("Legend"), html.Div(id="graph-legend")],
                                 id="graph-legend-box", className="graph-legend", open=True),
                    html.Div(id="graph-timeline", className="graph-timeline"),
                ], className="graph-stage"),
                html.Div(id="graph-panel", className="graph-panel load-area"),
            ], className="graph-body"),
        ], className="graph-card"),
    ], fluid=True)


# ----- Panel -----

def _go_to(node: dict, *content, where: str) -> html.Button:
    """A list entry that selects a node; ``where`` keeps the ids of several lists apart."""
    return html.Button(content, id={"type": "graph-goto", "node": node["id"], "where": where},
                       className="graph-row", n_clicks=0)


def _label(node: dict):
    return company_label(node["id"], node["name"]) if node["kind"] in ("company", "etf") else html.Span(node["name"])


def _signed(value: float | None, suffix: str = "", digits: int = 2) -> html.Span:
    if value is None:
        return html.Span("-", className="text-muted")
    color = "text-success" if value > 0 else "text-danger" if value < 0 else "text-muted"
    return html.Span(f"{value:+.{digits}f}{suffix}", className=f"graph-value {color}")


def _section(icon_name: str, title: str, rows: list, hint: str | None = None):
    if not rows:
        return None
    return html.Section([
        html.H6(icon_text(icon_name, title)),
        html.P(hint, className="small text-muted mb-1") if hint else None,
        *rows,
    ], className="graph-section")


def _key_value(label: str, value):
    return html.Div([html.Span(label), html.Strong(value)], className="kv-row")


def connection_text(link: dict, node_id: str) -> str:
    """What a link says, seen from one of its ends."""
    if link["kind"] == "relation":
        kind = link["type"]
        return RELATION_TYPES[kind] if link["source"] == node_id else PASSIVE.get(kind, RELATION_TYPES[kind])
    if link["kind"] == "correlation":
        text = "moves along" if link["sign"] > 0 else "moves the other way"
        return f"{text}, recently not" if link["broken"] else text
    if link["kind"] in ("news", "topic"):
        return f"{link['count']} shared article{'s' if link['count'] > 1 else ''}"
    return {"sector": "sector", "article": "named in the article"}[link["kind"]]


def _overview(graph: dict) -> html.Div:
    """Findings, shown while nothing is selected."""
    nodes = {node["id"]: node for node in graph["nodes"]}

    def pair(link, where, value):
        source, target = nodes[link["source"]], nodes[link["target"]]
        return _go_to(source, html.Span(f"{source['name']} / {target['name']}"), value, where=f"{where}-{target['id']}")

    companies = [node for node in nodes.values() if node["kind"] == "company" and node["mentions"]]
    rated = [node for node in companies if node["sentiment"] is not None]
    mood = sum(node["sentiment"] * node["mentions"] for node in rated) / sum(
        node["mentions"] for node in rated) if rated else None
    # One article says little about the mood around a company
    judged = sorted((node for node in rated if node["mentions"] >= MIN_MOOD_ARTICLES),
                    key=lambda node: -node["sentiment"])

    def extreme(label, node):
        return _go_to(node, _label(node), html.Small(label, className="text-muted"), _signed(node["sentiment"]),
                      where=f"mood-{label}")

    sections = [
        _section("activity", "At a glance", [
            _key_value("Companies in the news", f"{len(companies):,}"),
            _key_value("Average mood", _signed(mood)),
            _key_value("Stated relations", f"{sum(link['kind'] == 'relation' for link in graph['links']):,}"),
            *([extreme("best mood", judged[0]), extreme("worst mood", judged[-1])] if len(judged) > 1 else []),
        ]) if companies else None,
        _section("lightbulb", "Hidden candidates", [
            _go_to(nodes[item["id"]], _label(nodes[item["id"]]),
                   html.Small(f"via {nodes[item['via']]['name']}", className="text-muted"),
                   _signed(item["score"]), where="candidate") for item in graph["candidates"]
        ], "No news for two days, but closely connected with companies that have some. An estimate, not a signal."),
        _section("triangle-alert", "Price against the news", [
            _go_to(nodes[node], _label(nodes[node]), _signed(nodes[node]["prediction"]["move"], "%"),
                   where="contradiction") for node in graph["contradictions"]
        ], "Move since the last prediction"),
        _section("activity", "No longer moving together", [
            pair(link, "broken", html.Span(f"{link['strength'] * link['sign']:+.2f} to {link['recent']:+.2f}", className="graph-value"))
            for link in graph["broken"]
        ], "Correlation of three months, and of the last 20 sessions"),
        _section("sparkles", "New connections", [
            pair(link, f"new-{link['kind']}-{link.get('type', '')}", html.Small(connection_text(link, link["source"]), className="text-muted"))
            for link in graph["fresh"]
        ], "Since this week, not in the month before"),
        _section("waypoints", "Key companies", [
            _go_to(nodes[node], _label(nodes[node]), html.Small(f"{nodes[node]['mentions']} articles", className="text-muted"),
                   where="bridge") for node in graph["bridges"]
        ], "They connect the most others"),
    ]
    sections = [section for section in sections if section]
    return html.Div([
        html.P("Click a company for its news and connections. Drag to rotate, scroll to zoom.",
               className="small text-muted"),
        *(sections or [html.P("Nothing stands out in this period.", className="text-muted")]),
    ])


def _article(row: dict) -> html.Div:
    url = public_web_link(row["url"])
    title = html.A(row["title"], href=url, target="_blank", rel="noopener noreferrer") if url else html.Span(row["title"])
    return html.Div([
        title,
        html.Div([
            html.Small(f"{row['source']}, {format_time_ago(utc_now() - row['published_at'])}", className="text-muted",
                       title=f"{local_time(row['published_at']):%d %b %Y, %H:%M}"),
            _signed(row["sentiment"]),
        ]),
    ], className="graph-article")


def _evidence(link: dict, nodes: dict) -> html.Div:
    """A stated relation with the words it rests on."""
    url = public_web_link(link["url"])
    return html.Div([
        html.Div([
            html.Strong(nodes[link["source"]]["name"]), f" {RELATION_TYPES[link['type']]} ",
            html.Strong(nodes[link["target"]]["name"]), " ", _signed(link["effect"]),
        ]),
        html.Div(link["mechanism"], className="small") if link["mechanism"] else None,
        html.Blockquote(link["evidence"], className="small text-muted") if link["evidence"] else None,
        html.A(link["title"], href=url, target="_blank", rel="noopener noreferrer", className="small") if url else None,
    ], className="graph-article")


def _heading(*content) -> html.Div:
    return html.Div([
        html.Div(content, className="graph-title"),
        html.Button(icon("x"), id={"type": "graph-close", "index": 0}, className="graph-close",
                    title="Back to the overview", **{"aria-label": "Back to the overview"}),
    ], className="graph-heading")


def _node_panel(graph: dict, node: dict, days: int, events: list[str]) -> html.Div:
    nodes = {item["id"]: item for item in graph["nodes"]}
    links = [link for link in graph["links"] if node["id"] in (link["source"], link["target"])]
    connections = sorted((link for link in links if link["kind"] not in ("article", "sector")),
                         key=lambda link: (link["kind"] != "relation", -link["strength"]))[:MAX_CONNECTIONS]

    def other(link):
        return nodes[link["target"] if link["source"] == node["id"] else link["source"]]

    connection_rows = [
        _go_to(other(link), _label(other(link)), html.Small(connection_text(link, node["id"]), className="text-muted"),
               where=f"{link['kind']}-{link.get('type', '')}-{link['source'] == node['id']}") for link in connections
    ]
    if node["kind"] == "news":
        return html.Div([
            _heading(html.Strong(node["name"])),
            _key_value("Source", node["source"]),
            _key_value("Sentiment", _signed(node["sentiment"])),
            _key_value("Effect left", f"{node['fresh']:.0%}"),
            html.P(icon_text("triangle-alert", "The fact check found contradictions"), className="text-warning small mt-2")
            if node["doubtful"] else None,
            _section("building-2", "Effect on", [
                _go_to(other(link), _label(other(link)), _signed(link["effect"]), where="article")
                for link in links if link["kind"] == "article"]),
        ])

    with get_scoped_session() as db:
        if node["kind"] == "topic":
            articles = articles_of(db, None, days, topic=node["id"].removeprefix("topic:"), events=events)
        else:
            articles = articles_of(db, node["id"], days, events=events)
    if node["kind"] == "topic":
        return html.Div([
            _heading(html.Strong(node["name"])), _key_value("Articles", node["mentions"]),
            _section("building-2", "Companies", connection_rows),
            _section("newspaper", "Latest news", [_article(row) for row in articles]),
        ])

    prediction, hits = node["prediction"], node["hit_rate"]
    tradable = node["kind"] != "sector"
    relations = [link for link in connections if link["kind"] == "relation"]
    return html.Div([
        _heading(_label(node), html.Small(node["id"], className="text-muted") if tradable else None),
        _key_value("Articles", node["mentions"]),
        _key_value("News sentiment", _signed(node["sentiment"]) if node["mentions"] else "-"),
        _key_value(f"Prediction ({prediction['horizon']})", html.Span([
            direction_icon(prediction["direction"]), f" {prediction['expected']:+.2f}%, {prediction['confidence']:.0%} sure",
        ])) if prediction else None,
        _key_value("Move since then", _signed(prediction["move"], "%")) if prediction and prediction["move"] is not None else None,
        _key_value("Hit rate, 90 days", f"{hits['hits'] / hits['scored']:.0%} of {hits['scored']}") if hits else None,
        _key_value("Earnings surprise", f"{node['surprise']:.1f} times the usual") if node["surprise"] else None,
        html.Div([
            dbc.Button(icon_text("chart-candlestick", "Chart"), id={"type": "graph-chart", "symbol": node["id"]},
                       size="sm", color="primary", n_clicks=0),
            dbc.Button(icon_text("trending-down", "What if bad news"), id={"type": "graph-what-if", "sign": "bad"},
                       size="sm", color="secondary", outline=True, n_clicks=0),
            dbc.Button(icon_text("trending-up", "Good news"), id={"type": "graph-what-if", "sign": "good"},
                       size="sm", color="secondary", outline=True, n_clicks=0),
        ], className="graph-actions") if tradable else None,
        html.Div(id={"type": "graph-what-if-result", "index": 0}),
        html.Div([
            dcc.Dropdown(id={"type": "graph-path-to", "index": 0}, placeholder="How is it connected with ...", options=[
                {"label": f"{item['name']} ({item['id']})", "value": item["id"]}
                for item in sorted(nodes.values(), key=lambda item: item["name"])
                if item["kind"] in ("company", "etf") and item["id"] != node["id"]
            ]),
            html.Div(id={"type": "graph-path-result", "index": 0}),
        ], className="mt-3") if tradable else None,
        _section("scroll-text", "Stated by the news", [_evidence(link, nodes) for link in relations]),
        _section("waypoints", "Strongest connections", connection_rows),
        _section("newspaper", "Latest news", [_article(row) for row in articles]),
    ])


def _link_panel(graph: dict, source: str, target: str, days: int, events: list[str]) -> html.Div | None:
    nodes = {node["id"]: node for node in graph["nodes"]}
    links = [link for link in graph["links"] if {link["source"], link["target"]} == {source, target}]
    if not links:
        return None
    a, b = nodes[source], nodes[target]
    priced = [node["id"] for node in (a, b) if node["kind"] in ("company", "etf", "sector")]
    topic = next((node["id"].removeprefix("topic:") for node in (a, b) if node["kind"] == "topic"), None)
    articles = []
    if len(priced) == 2 or topic and priced:
        with get_scoped_session() as db:
            articles = articles_of(db, priced[0], days, other=priced[1] if len(priced) == 2 else None,
                                   topic=topic, events=events)
    correlation = next((link for link in links if link["kind"] == "correlation"), None)
    return html.Div([
        _heading(html.Strong(f"{a['name']} / {b['name']}")),
        _go_to(a, _label(a), where="end"), _go_to(b, _label(b), where="end"),
        _key_value("Correlation, 3 months", f"{correlation['strength'] * correlation['sign']:+.2f}") if correlation else None,
        _key_value("Last 20 sessions", f"{correlation['recent']:+.2f}")
        if correlation and correlation["recent"] is not None else None,
        _section("scroll-text", "Stated by the news", [_evidence(link, nodes) for link in links if link["kind"] == "relation"]),
        _section("newspaper", "Shared news", [_article(row) for row in articles]),
    ])


def _shock_rows(graph: dict, shock: dict[str, dict]) -> html.Div:
    nodes = {node["id"]: node for node in graph["nodes"]}
    hits = sorted(((node, hit) for node, hit in shock.items() if hit["step"]), key=lambda item: -abs(item[1]["effect"]))
    if not hits:
        return html.P("No stated relation or correlation leads on from here.", className="small text-muted mt-2")
    return html.Div([
        _section("zap", "Would reach", [
            _go_to(nodes[node], _label(nodes[node]), html.Small(f"via {nodes[hit['via']]['name']}", className="text-muted"),
                   _signed(hit["effect"]), where="shock") for node, hit in hits[:10]
        ], "Rough estimate from stated relations and correlations; 1 is the full effect."),
        dbc.Button("Clear", id={"type": "graph-what-if", "sign": "clear"}, size="sm", color="link", n_clicks=0),
    ])


def _path_rows(graph: dict, path: list[dict], start: str) -> html.Div:
    nodes = {node["id"]: node for node in graph["nodes"]}
    if not path:
        return html.P("No connection in this period.", className="small text-muted mt-2")
    rows, here = [], start
    for link in path:
        step = link["target"] if link["source"] == here else link["source"]
        rows.append(_go_to(nodes[step], _label(nodes[step]),
                           html.Small(connection_text(link, here), className="text-muted"), where="path"))
        here = step
    return _section("waypoints", f"{len(path)} step{'s' if len(path) > 1 else ''} from {nodes[start]['name']}", rows)


def register_callbacks(app):
    """Register graph tab callbacks."""

    @app.callback(
        Output("graph-data", "data"),
        Output("graph-loaded", "data"),
        tab_tick("graph"),
        Input("graph-days", "value"),
        Input("graph-events", "value"),
        Input("graph-refresh", "n_clicks"),
        State("tabs", "active_tab"),
        State("graph-loaded", "data"),
        State("graph-selected", "data"),
        prevent_initial_call=True,
    )
    @safe_callback(default_return=({"error": True}, None))
    def update_graph(tick, days, events, refresh, active_tab, loaded, selected):
        if active_tab != "graph":
            raise dash.exceptions.PreventUpdate
        if ctx.triggered_id == "graph-refresh":
            load_graph.cache_invalidate()
        graph = load_graph(days, sorted(events or []))
        version = f"{days} {events} {graph['end']}"
        if version == loaded:
            raise dash.exceptions.PreventUpdate  # the browser has it
        # A panel in use keeps its place, and the estimate or path it shows
        in_use = ctx.triggered_id == "tick-graph" and loaded and selected
        return graph, dash.no_update if in_use else version

    for function, output, inputs, state in (
        ("draw", Output("graph-count", "children"),
         [Input("graph-data", "data"), Input("graph-layers", "value"), Input("graph-strength", "value"),
          Input("graph-sector", "value"), Input("graph-color", "value"), Input("graph-focus", "value"),
          Input("graph-selected", "data"), Input("graph-shock", "data"), Input("graph-path", "data"),
          Input("graph-flat", "value")], []),
        ("options", [Output("graph-search", "options"), Output("graph-sector", "options"), Output("graph-regime", "children")],
         [Input("graph-data", "data")], []),
        ("onSearch", Output("graph-selected", "data", allow_duplicate=True), [Input("graph-search", "value")], []),
        ("onGoTo", Output("graph-selected", "data", allow_duplicate=True),
         [Input({"type": "graph-goto", "node": ALL, "where": ALL}, "n_clicks"),
          Input({"type": "graph-close", "index": ALL}, "n_clicks")], []),
        ("onOpen", [Output("tabs", "active_tab", allow_duplicate=True), Output("graph-selected", "data", allow_duplicate=True),
                    Output("prediction-modal", "is_open", allow_duplicate=True)],
         [Input({"type": "graph-open", "symbol": ALL, "where": ALL}, "n_clicks")], []),
        ("saveImage", Output("graph-image", "title"), [Input("graph-image", "n_clicks")], []),
        ("onTab", Output("graph-canvas", "title"), [Input("tabs", "active_tab"), Input("graph-fit", "n_clicks")], []),
    ):
        app.clientside_callback(ClientsideFunction("graph", function), output, inputs, state, prevent_initial_call=True)

    @app.callback(
        Output("graph-panel", "children"),
        Input("graph-loaded", "data"),
        Input("graph-selected", "data"),
        State("graph-days", "value"),
        State("graph-events", "value"),
        prevent_initial_call=True,
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load the details"), className="text-warning"))
    def update_panel(loaded, selected, days, events):
        if not loaded:
            return html.Div(icon_text("triangle-alert", "Unable to load the graph"), className="text-warning")
        events = sorted(events or [])
        graph = load_graph(days, events)
        panel = None
        if (selected or {}).get("target"):
            panel = _link_panel(graph, selected["source"], selected["target"], days, events)
        elif (selected or {}).get("id"):
            node = next((node for node in graph["nodes"] if node["id"] == selected["id"]), None)
            panel = node and _node_panel(graph, node, days, events)
        if panel is None and selected:
            return html.Div([
                html.P(icon_text("info", f"No news or connections of {selected.get('id') or 'this pair'} in this period."),
                       className="text-warning"),
                _overview(graph),
            ])
        return panel or _overview(graph)

    @app.callback(
        Output("graph-shock", "data"),
        Output({"type": "graph-what-if-result", "index": ALL}, "children"),
        Input({"type": "graph-what-if", "sign": ALL}, "n_clicks"),
        Input("graph-selected", "data"),
        Input("graph-days", "value"),
        Input("graph-events", "value"),
        prevent_initial_call=True,
    )
    def simulate_shock(clicks, selected, days, events):
        results = len(ctx.outputs_list[1])
        trigger = ctx.triggered_id
        # Another company or other news, or the buttons were only drawn: an estimate of before is outdated
        if not isinstance(trigger, dict) or not any(clicks) or not (selected or {}).get("id") or trigger["sign"] == "clear":
            return None, [None] * results
        graph = load_graph(days, sorted(events or []))
        shock = spread_shock(graph["links"], selected["id"], negative=trigger["sign"] == "bad")
        return {node: hit["effect"] for node, hit in shock.items()}, [_shock_rows(graph, shock)] * results

    @app.callback(
        Output("graph-path", "data"),
        Output({"type": "graph-path-result", "index": ALL}, "children"),
        Input({"type": "graph-path-to", "index": ALL}, "value"),
        Input("graph-selected", "data"),
        State("graph-days", "value"),
        State("graph-events", "value"),
        prevent_initial_call=True,
    )
    def show_path(targets, selected, days, events):
        results = len(ctx.outputs_list[1])
        start = (selected or {}).get("id")
        if ctx.triggered_id == "graph-selected" or not start or not any(targets):
            return None, [None] * results
        graph = load_graph(days, sorted(events or []))
        path = find_path(graph["links"], start, targets[0])
        ends = [[link["source"], link["target"], link["kind"], link.get("type")] for link in path]
        return ends or None, [_path_rows(graph, path, start)] * results

    @app.callback(
        Output("tabs", "active_tab", allow_duplicate=True),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "graph-chart", "symbol": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )
    def open_company_chart(clicks, tabs_data):
        if not any(clicks) or not tabs_data:
            raise dash.exceptions.PreventUpdate
        return "charts", open_chart(tabs_data, "", ctx.triggered_id["symbol"], "3mo")[0]
