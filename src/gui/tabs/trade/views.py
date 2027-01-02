"""Trade tab: tables and notes."""
from datetime import date, datetime

import dash_bootstrap_components as dbc
from dash import html

from src.gui.components import metric_card
from src.gui.tabs.portfolio.advice import (
    _activity_note,
    _hit_rate_note,
    _order,
    _record_button,
    _signal_cell,
)
from src.gui.tabs.portfolio.common import DAY_TRADE_PLACE, _security, _shares, _table, _why
from src.gui.utils.icons import direction_icon
from src.gui.utils.key_figures import counted
from src.gui.utils.price_format import format_money, gain_class
from src.gui.utils.strategy_style import EVIDENCE_COLORS
from src.gui.utils.time_format import local_time
from src.services.day_trading import DAY_COST_PCT, DayTrade
from src.services.portfolio_advice import (
    HIT_RATE_DAYS,
    MIN_SCORED,
    may_be_luck,
    waiting_time,
    yardstick,
)
from src.services.portfolio_ledger import DAY_TRADE_NOTE, plain_number
from src.strategies.catalog import DIRECTIONS, EVIDENCE, load_strategies
from src.strategies.schedule import Slot, dated_trades, day_trades, session_hours

from .data import BUY, SELL, SHORT, Board, Order, StockSignal

PLACE = "trade"
_STOCKS_SHOWN = 15
_BADGES = {BUY: ("Buy", "success"), SELL: ("Sell", "danger"), SHORT: ("Sell short", "warning")}


def _badge(action: str) -> dbc.Badge:
    text, color = _BADGES[action]
    return dbc.Badge(text, color=color)


def session_line(session: date, now: datetime) -> list:
    opening, close = session_hours(session)
    state = "Open now" if opening <= now else "Next session"
    return [html.Span([html.Strong(f"{state}: New York, {local_time(opening):%a, %d %b %Y}"),
                       f", {local_time(opening):%H:%M} to {local_time(close):%H:%M} your time."]),
            html.Span("Money, limits and fees are set in the Portfolio tab. Nothing is ordered automatically.")]


def _planned_note(board: Board, symbol: str) -> html.Small | None:
    """Points out that the list above already says something about the security."""
    if symbol in {item.symbol for item in board.open_day_trades}:
        return html.Small("Open day trade", className="text-warning d-block")
    if symbol in board.plan.bought:
        return html.Small("Bought today", className="text-muted d-block")
    planned = board.planned(symbol)
    if planned is None:
        return None
    text, tone = (("To be sold above", "text-warning") if planned == SELL else ("Also a purchase above", "text-muted"))
    return html.Small(text, className=f"{tone} d-block")


def _total(orders: list[Order], base: str) -> str:
    return format_money(sum(order.amount for order in orders), base) if orders else "Nothing to do"


def figures(board: Board, base: str) -> list[dbc.Card]:
    sales = [order for order in board.orders if order.action == SELL]
    buys = [order for order in board.orders if order.action == BUY]
    sized = [trade for trade in board.day_trades if trade.amount]
    return [
        metric_card("trending-down", "Sell", str(len(sales)), meta_left=_total(sales, base)),
        metric_card("trending-up", "Buy", str(len(buys)), meta_left=_total(buys, base)),
        metric_card("clock", "Day trades", "0", meta_left="Nothing to do, predictions unproven") if board.day_unproven else
        metric_card("clock", "Day trades", str(sum(trade.net_pct(board.plan.rules) > 0 for trade in board.day_trades)),
                    meta_left=f"{len(sized)} with an amount"),
        metric_card("lightbulb", "Stocks with a signal", str(len(board.stocks)) if board.fresh else "\u2014",
                    meta_left="From the strategies" if board.fresh else "Not checked yet"),
        metric_card("wallet", "Money left", format_money(board.money_left, base), meta_left="After everything below",
                    meta_right=f"+{format_money(board.proceeds, base)} once sold" if sales else None),
    ]


def _order_row(order: Order, board: Board, base: str) -> html.Tr:
    sigma = order.signal.sigma_pct if order.signal and order.action == BUY else None
    return html.Tr([
        html.Td(_badge(order.action)),
        _security(order.symbol, order.name, *filter(None, [order.alias])),
        html.Td(_order(order.amount, order.price, sigma, base), className="text-nowrap"),
        _signal_cell(order.signal, order.symbol) if order.signal else html.Td("\u2014", className="text-muted"),
        html.Td([order.source, html.Small(order.hold, className="text-muted d-block", title=order.hold) if order.hold else None,
                 _why(list(order.reasons), order.signal, board.evidence["orders"].get(
            order.signal.entity_id) if order.signal else None)], className="cell-fill"),
        html.Td(None if order.is_index else _record_button(
            order.action, order.symbol, order.amount, order.price, base, order.brokers, PLACE)),
    ])


def _done_part(board: Board, base: str) -> list:
    """What was recorded today, and whether the money takes it into account."""
    parts = []
    if board.done:
        parts.append(html.Details([
            html.Summary(f"Done today: {counted(len(board.done), 'trade')}"),
            html.Ul([html.Li(f"{'Bought' if trade.kind == 'buy' else 'Sold'} {plain_number(round(trade.quantity, 4))} "
                             f"{trade.symbol} at {format_money(float(trade.price), trade.currency)} ({trade.broker})")
                     for trade in board.done], className="mb-0 mt-1"),
        ], className="small mb-2"))
    if board.fixed_money:
        if board.done:
            parts.append(html.P("You named the money to invest in the Portfolio tab. Trades do not reduce it, so lower it "
                                "after a purchase.", className="small text-warning"))
    elif abs(board.unbooked) >= 0.01:
        change = (f"cost {format_money(-board.unbooked, base)} more than they brought in" if board.unbooked < 0 else
                  f"brought in {format_money(board.unbooked, base)} more than they cost")
        parts.append(html.P(f"The trades recorded since you entered your cash {change}. That is taken into account here. "
                            "If your balance already includes them, save it again in the Portfolio tab.",
                            className="small text-muted"))
    return parts


def _why_nothing(board: Board) -> str:
    if board.emergency:
        return "The emergency plan asks for no sale, and purchases are paused."
    if board.plan.unproven:
        return f"No holding is above your limit. The news are no reason to trade yet: {board.plan.doubt}."
    return "No holding has to be reduced, and there is no purchase that fits the signals, your money and your limits."


def orders_view(board: Board, base: str) -> html.Div:
    plan = board.plan
    watched = [idea for idea in plan.ideas if idea.symbol not in plan.orders]
    acted = {order.symbol for order in board.orders} | {item.symbol for item in board.open_day_trades}
    kept = sum(holding.symbol not in acted for holding in plan.holdings)
    parts = [_hit_rate_note(plan.hit_count, plan.hit_rate, plan.always_up, board.judged), _activity_note(*board.activity)]
    if board.emergency:
        parts.append(dbc.Alert("The emergency mode is active: purchases from the news and day trades are paused, and "
                               "the sales are those of the emergency plan.", color="danger"))
    if board.orders:
        parts.append(html.Div(_table(
            ["Action", "Security", "Order", "News signal", "Reason", ""],
            [_order_row(order, board, base) for order in board.orders]), className="table-responsive why-table"))
    else:
        parts.append(html.P([html.Strong("Nothing to buy or sell now. "), _why_nothing(board)]))
    parts += _done_part(board, base)
    if kept:
        parts.append(html.P(f"Keep your other {counted(kept, 'holding')} unchanged.", className="small text-muted"))
    if watched:
        parts.append(html.Details([
            html.Summary(f"Watch list: {len(watched)} with good news, but no purchase"),
            html.Ul([html.Li([html.Strong(idea.signal.name), f" ({idea.symbol}): {plan.obstacle(idea)}."])
                     for idea in watched], className="mb-0 mt-1"),
        ], className="small"))
    return html.Div(parts)


def _day_note(board: Board) -> dbc.Alert:
    count, rate, always_up = board.day_hits
    if count < MIN_SCORED:
        return dbc.Alert(f"Only {count} one-day predictions of a rise or fall ended in the last {HIT_RATE_DAYS} days. It "
                         f"takes {MIN_SCORED} to tell whether they work. {waiting_time(board.day_judged)} Until then only the direction is shown, without amounts.", color="warning")
    text = (f"{rate:.0%} of {count:,} one-day predictions of a rise or fall in the last {HIT_RATE_DAYS} days had the right "
            "direction. ")
    if board.day_failing:
        return dbc.Alert(f"{text}That is no better than {yardstick(always_up)}, so only the direction is shown, without "
                         "amounts.", color="danger")
    if may_be_luck(count, rate, always_up):
        return dbc.Alert(f"{text}That is better than {yardstick(always_up)}, but by so little that it can be luck.",
                         color="warning")
    return dbc.Alert(f"{text}Costs of trading are not included.", color="info")


def _day_row(trade: DayTrade, board: Board, base: str) -> html.Tr:
    signal = trade.signal
    badge = (html.Span([direction_icon("down" if trade.short else "up"), " may fall" if trade.short else " may rise"])
             if board.day_unproven else _badge(SHORT if trade.short else BUY))
    size = [html.Div(format_money(trade.amount, base), className="cell-name"),
            html.Small(_shares(trade.amount, trade.base_price), className="text-muted d-block")] if trade.amount else [
        html.Div(f"up to {format_money(trade.instead, base)}"),
        html.Small("instead of a purchase", className="text-muted d-block")] if trade.instead else "\u2014"
    amount, net = trade.amount or trade.instead, trade.net_pct(board.plan.rules)
    return html.Tr([
        html.Td([badge, _planned_note(board, signal.entity_id)], className="text-nowrap"),
        _security(signal.entity_id, signal.name),
        html.Td(size, className="text-nowrap"),
        html.Td(format_money(trade.price, trade.currency), className="text-nowrap"),
        html.Td([format_money(trade.stop, trade.currency), html.Small(
            f"loses {format_money(trade.loss, base)}" if trade.loss else f"{trade.move_pct:.1f}% away",
            className="text-muted d-block")], className="text-nowrap"),
        html.Td([f"{trade.gain_pct:+.1f}%, after costs ", html.Strong(f"{net:+.1f}%", className="text-muted" if board.day_unproven else gain_class(net)),
                 html.Small("Costs more than it is expected to bring", className="text-warning d-block") if net <= 0 else None,
                 _why(
            ["Based on the predictions for one day that were made since the last close. The stop is one usual daily move "
             "away from the current price.",
             f"The costs are {DAY_COST_PCT}% for spread and slippage of a large stock, and your fees for two orders."], None, None), *_articles(board, signal)], className="cell-fill"),
        # The trade form knows no short sales
        html.Td(_record_button(BUY, signal.entity_id, amount, trade.base_price, base, place=DAY_TRADE_PLACE)
                if amount and not trade.short else None),
    ])


def _articles(board: Board, signal) -> list:
    articles = board.evidence["day"].get(signal.entity_id) or []
    return [html.Small(articles[0]["title"], className="text-muted", title=articles[0]["title"])] if articles else []


def _open_part(board: Board, base: str) -> list:
    """Day trades that were not sold yet, with a warning once their session is over."""
    if not board.open_day_trades:
        return []
    close = f"{local_time(session_hours(board.session)[1]):%a, %H:%M}"
    late = [item for item in board.open_day_trades if item.session < board.session]
    return [
        html.H6("Open day trades"),
        dbc.Alert(f"{counted(len(late), 'day trade')} should have been sold already. Sell at the next chance, or remove "
                  f"\"{DAY_TRADE_NOTE}\" from the note of the purchase if you want to keep the shares.",
                  color="danger", className="py-2") if late else None,
        html.Div(_table(["Security", "Shares", "Broker", "Since the purchase", "Sell by", ""], [html.Tr([
            _security(item.symbol, item.name),
            html.Td(plain_number(round(item.quantity, 4))),
            html.Td(item.broker),
            html.Td("\u2014" if item.gain_pct is None else f"{item.gain_pct:+.1f}%", className=gain_class(item.gain_pct, 1)),
            html.Td(html.Strong(f"Overdue since {item.session:%a, %d %b}", className="text-danger") if item in late else close,
                    className="text-nowrap"),
            html.Td(_record_button("sell", item.symbol, item.quantity * item.price, item.price, base, (item.broker,), "trade-open")
                    if item.price else None),
        ]) for item in board.open_day_trades]), className="table-responsive mb-3")]


def day_view(board: Board, base: str) -> html.Div:
    parts = [*_open_part(board, base), _day_note(board)]
    if board.day_trades:
        parts += [
            html.Div(_table(["Action", "Security", "Order", "Last price", "Stop", "Expected gain", ""],
                            [_day_row(trade, board, base) for trade in board.day_trades]),
                     className="table-responsive why-table"),
            html.P("These are only directions. Do not trade them yet." if board.day_unproven else
                   "Open after the session starts and close before it ends. The prices are the latest known ones, so move "
                   "the stop along with your real purchase price. A price can jump over a stop, and a short sale can lose "
                   "more than you put in. Most private day traders lose money.", className="small text-muted mb-0"),
        ]
        if not board.day_unproven and not any(trade.amount for trade in board.day_trades):
            parts.insert(len(parts) - 2, html.P("Day trades are paused by the emergency mode." if board.emergency else
                                   "The purchases above use your money. An amount here is for that trade alone, "
                                   "in place of purchases above." if any(trade.instead for trade in board.day_trades) else
                                   "There is too little money for a sensible day trade."
                                   if any(trade.gain_pct > DAY_COST_PCT for trade in board.day_trades) else
                                   "None of them is expected to bring more than it costs.", className="small"))
    else:
        parts.append(html.P("There are no clear one-day predictions since the last close.", className="text-muted mb-0"))
    return html.Div(parts)


def _names(ids) -> str:
    return ", ".join(load_strategies()[name].name for name in ids)


def _stock_row(stock: StockSignal, board: Board, base: str) -> html.Tr:
    agree = {None: "No recent news", "flat": "Neutral", stock.action: "Agree"}.get(stock.news, "Disagree")
    return html.Tr([
        html.Td([_badge(stock.action), _planned_note(board, stock.symbol)], className="text-nowrap"),
        _security(stock.symbol, stock.name),
        html.Td(f"at most {format_money(stock.most, base)}" if stock.most else "\u2014", className="text-nowrap"),
        html.Td(agree, className="text-nowrap" + (" text-muted" if stock.news is None else "")),
        html.Td([_names(stock.strategies),
                 html.Small(f"Better than average in our test: {_names(stock.proven)}", className="text-success d-block")
                 if stock.proven else None,
                 html.Small(f"The opposite say: {_names(stock.against)}", className="text-warning d-block")
                 if stock.against else None]),
    ])


def strategies_view(board: Board, base: str, checking: bool, problem: str | None) -> html.Div:
    parts = []
    if problem:
        parts.append(dbc.Alert(f"Not started: {problem}.", color="warning", className="py-2"))
    if checking:
        parts.append(dbc.Alert("The signals are being checked. The list appears here by itself.", color="info", className="py-2"))
    if not board.fresh:
        text = ("The signals have not been checked yet." if board.signals is None else
                f"The last check was for {date.fromisoformat(board.signals['trade_on']):%a, %d %b} and is out of date.")
        return html.Div([*parts, None if checking else html.P(f"{text} Press Check signals.", className="text-warning mb-0")])
    opening = date.fromisoformat(board.signals["trade_on"])
    parts.append(html.P(
        f"For the open of {opening:%a, %d %b}, from {board.signals['stocks']} large US stocks. There is an amount only if a "
        "rule behind the purchase did better than the average in our test and nothing speaks against it. Each amount is "
        "for that stock alone; together they must not exceed your money.", className="small text-muted"))
    if board.stocks:
        parts.append(html.Div(_table(["Action", "Security", "Order", "News predictions", "Strategies"],
                                     [_stock_row(stock, board, base) for stock in board.stocks[:_STOCKS_SHOWN]]),
                              className="table-responsive"))
    else:
        parts.append(html.P("No rule has a new signal.", className="text-muted"))
    if (more := len(board.stocks) - _STOCKS_SHOWN) > 0:
        parts.append(html.P(f"{counted(more, 'more stock')} with a signal: see the Strategies tab.", className="small text-muted"))
    if board.left_out:
        parts.append(html.P(f"Left out, because they did worse than the average in our test: {_names(board.left_out)}.",
                            className="small text-muted mb-0"))
    return html.Div(parts)


def _clock(slot: Slot) -> str:
    start = f"{local_time(slot.at):%H:%M}"
    return f"{start} to {local_time(slot.until):%H:%M}" if slot.until and slot.until > slot.at else start


def _slot_row(slot: Slot) -> html.Tr:
    strategy = load_strategies()[slot.strategy_id]
    return html.Tr([
        html.Td(_clock(slot), className="text-nowrap"),
        html.Td([html.Div(slot.title, className="cell-name"), html.Small(slot.detail or strategy.summary, className="text-muted"),
                 html.Details([html.Summary("How"), html.P([html.Strong("Entry: "), strategy.entry], className="mb-1 mt-1"),
                               html.P([html.Strong("Exit: "), strategy.exit], className="mb-0")],
                              className="small why-details")]),
        html.Td(DIRECTIONS[strategy.direction], className="text-nowrap"),
        html.Td(f"{local_time(slot.out_by):%H:%M}" if slot.out_by else "\u2014"),
        html.Td(dbc.Badge(EVIDENCE[strategy.evidence], color=EVIDENCE_COLORS[strategy.evidence])),
    ])


def _slot_table(slots: list[Slot]) -> html.Div:
    return html.Div(_table(["Entry", "Strategy", "Direction", "Out by", "Evidence"], [_slot_row(slot) for slot in slots]),
                    className="table-responsive")


def timetable(session: date, show_all: bool) -> html.Div:
    """When the strategies act in the session, in the user's time."""
    strategies = load_strategies()
    slots = sorted(day_trades(session, session) + dated_trades(session, session), key=lambda slot: (slot.at, slot.title))
    shown = [slot for slot in slots if show_all or strategies[slot.strategy_id].evidence in ("supported", "mixed")]
    parts = [html.P("Times in your time zone. These are rules to look for, no finished trades: whether one applies is only "
                    "visible in the prices of the day, which the system does not watch.", className="small text-muted")]
    within = [slot for slot in shown if slot.out_by]
    longer = [slot for slot in shown if not slot.out_by]
    if within:
        parts += [html.H6("Within the day"), _slot_table(within)]
    if longer:
        parts.append(html.Details([
            html.Summary(f"Held overnight or longer: {counted(len(longer), 'strategy rule')} due in this session"),
            _slot_table(longer)], className="mb-2"))
    if hidden := len(slots) - len(shown):
        parts.append(html.P(f"{counted(hidden, 'strategy rule')} with weak or no "
                            "evidence hidden.", className="small text-muted mb-0"))
    return html.Div(parts)
