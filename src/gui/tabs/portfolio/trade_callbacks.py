"""Portfolio tab: callbacks that record, import and export trades."""

import base64
import binascii
import csv
from datetime import date

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, html
from dash.exceptions import PreventUpdate
from sqlalchemy import select

from src.gui.utils.callbacks import handle_private_callback_error, safe_callback
from src.models.database import get_scoped_session
from src.models.portfolio import PortfolioAsset, PortfolioTransaction
from src.services.market_data import market_data
from src.services.portfolio_csv import (
    MAX_CSV_BYTES,
    export_trades,
    form_number,
    import_rows,
    read_rows,
    trade_numbers,
)
from src.services.portfolio_ledger import (
    DAY_TRADE_NOTE,
    PortfolioInputError,
    complete_amounts,
    delete_transaction,
    save_transaction,
    set_cash,
    set_trade_dates,
)
from src.services.portfolio_paste import read_positions
from src.services.portfolio_valuation import quote_price, unusual_price

from .common import _KIND_HELP, DAY_TRADE_PLACE
from .forms import _dates_rows, _find_symbol, _paste_preview, _trade_total

# Fields of the trade dialog, in the order of its callbacks
_FORM = ["kind", "date", "symbol", "broker", "quantity", "price", "amount", "trade-currency",
        "fee", "prediction-ticker", "note"]


def register_trade_callbacks(app) -> None:

    @app.callback(
        [Output("portfolio-modal", "is_open"), Output("portfolio-modal-title", "children"),
         Output("portfolio-edit-id", "data"), Output("portfolio-delete-area", "style"),
         Output("portfolio-form-error", "children"),
         *(Output(f"portfolio-{name}", "value") for name in _FORM)],
        [Input("portfolio-add", "n_clicks"),
         Input({"type": "portfolio-trade", "action": ALL, "symbol": ALL, "broker": ALL}, "n_clicks"),
         Input({"type": "portfolio-order", "place": ALL, "action": ALL, "symbol": ALL, "quantity": ALL, "price": ALL,
                "currency": ALL, "broker": ALL}, "n_clicks"),
         Input({"type": "portfolio-edit", "index": ALL}, "n_clicks")],
        State("portfolio-base", "value"),
        prevent_initial_call=True,
    )
    @safe_callback(log_traceback=False)
    def open_form(_add, _trade, _order, _edit, base):
        # Buttons that were just drawn trigger the callback without a click
        if not ctx.triggered or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        source = ctx.triggered_id
        values = dict.fromkeys(_FORM) | {"kind": "buy", "date": date.today().isoformat(), "trade-currency": base}
        title, edit_id = "Add trade", None
        with get_scoped_session() as db:
            if isinstance(source, dict) and source["type"] == "portfolio-edit":
                title, edit_id = "Edit trade", source["index"]
                item = db.get(PortfolioTransaction, edit_id)
                if item is None:
                    raise PreventUpdate
                values |= {
                    "kind": item.kind, "date": item.traded_on.isoformat(), "symbol": item.symbol,
                    "broker": item.broker,
                    "quantity": form_number(item.quantity) if item.kind != "dividend" else None,
                    "price": form_number(item.price) if item.kind in ("buy", "sell") else None,
                    "amount": form_number(item.price) if item.kind == "dividend" else None,
                    "fee": form_number(item.fee or None), "trade-currency": item.currency, "note": item.note,
                }
            elif isinstance(source, dict):
                latest = db.scalar(
                    select(PortfolioTransaction).where(PortfolioTransaction.symbol == source["symbol"])
                    .order_by(PortfolioTransaction.traded_on.desc()).limit(1))
                values |= {"kind": source["action"], "symbol": source["symbol"],
                           "broker": source["broker"] or None}
                if source["type"] == "portfolio-order":
                    values |= {"quantity": form_number(source["quantity"]), "price": form_number(source["price"]),
                               "trade-currency": source["currency"],
                               "note": DAY_TRADE_NOTE if source["place"] == DAY_TRADE_PLACE else None}
                elif latest:
                    values["trade-currency"] = latest.currency
            if values["symbol"] and (asset := db.get(PortfolioAsset, values["symbol"])):
                values["prediction-ticker"] = asset.prediction_ticker
        delete_style = {} if edit_id else {"display": "none"}
        return True, title, edit_id, delete_style, None, *(values[name] for name in _FORM)

    @app.callback(
        [Output("portfolio-modal", "is_open", allow_duplicate=True),
         Output("portfolio-form-error", "children", allow_duplicate=True),
         Output("portfolio-status", "children"), Output("portfolio-changed", "data")],
        [Input("portfolio-save", "n_clicks"), Input("portfolio-delete", "submit_n_clicks"),
         Input("portfolio-cancel", "n_clicks")],
        [State("portfolio-edit-id", "data"), State("portfolio-changed", "data"),
         *(State(f"portfolio-{name}", "value") for name in _FORM)],
        prevent_initial_call=True, on_error=handle_private_callback_error,
        running=[(Output("portfolio-save", "disabled"), True, False)],  # a double click would save twice
    )
    def submit_form(save, delete, cancel, edit_id, changed, *values):
        keep = dash.no_update
        if not (save or delete or cancel):
            raise PreventUpdate
        if ctx.triggered_id == "portfolio-cancel":
            return False, None, keep, keep
        try:
            if ctx.triggered_id == "portfolio-delete":
                with get_scoped_session() as db:
                    delete_transaction(db, edit_id)
                status = dbc.Alert("Trade deleted.", color="success", duration=4000)
            else:
                data = dict(zip(_FORM, values, strict=True))
                data |= trade_numbers(**{name: data[name] for name in ("quantity", "price", "amount", "fee")})
                symbol, quote = _find_symbol(data["symbol"])
                with get_scoped_session() as db:
                    item = save_transaction(
                        db, symbol=symbol, broker=data["broker"], kind=data["kind"],
                        traded_on=data["date"], quantity=data["quantity"], price=data["price"],
                        amount=data["amount"], fee=data["fee"], currency=data["trade-currency"],
                        note=data["note"], quote=quote,
                        # Left empty, it removes the ticker only when editing
                        prediction_ticker=data["prediction-ticker"] or ("" if edit_id else None),
                        transaction_id=edit_id,
                    )
                    trade = (float(item.price), item.currency, item.traded_on)
                warning = unusual_price(quote, symbol, *trade) if data["kind"] in ("buy", "sell") else None
                if warning:
                    status = dbc.Alert(f"Saved, but please check. {warning}", color="warning", dismissable=True)
                elif quote_price(quote):
                    status = dbc.Alert(f"Saved: {quote['name']} ({symbol}).", color="success", duration=5000)
                else:
                    status = dbc.Alert(
                        f"Saved, but there is no price for {symbol} at the moment. If it stays like this, "
                        "check the symbol: shares on Xetra end in .DE.", color="warning", dismissable=True)
        except PortfolioInputError as error:
            return keep, dbc.Alert(str(error), color="danger", className="mb-0"), keep, keep
        return False, None, status, (changed or 0) + 1

    @app.callback(
        Output("portfolio-total", "children"),
        [Input("portfolio-kind", "value"), Input("portfolio-quantity", "value"), Input("portfolio-price", "value"),
         Input("portfolio-amount", "value"), Input("portfolio-trade-currency", "value")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
    )
    def show_total(kind, quantity, price, amount, currency):
        return _trade_total(kind, quantity, price, amount, currency)

    @app.callback(
        [Output("portfolio-kind-help", "children"), Output("portfolio-quantity", "disabled"),
         Output("portfolio-price", "disabled"), Output("portfolio-amount", "disabled"),
         Output("portfolio-fee", "disabled")],
        Input("portfolio-kind", "value"), prevent_initial_call=True,
    )
    def adapt_form(kind):
        dividend, split = kind == "dividend", kind == "split"
        return _KIND_HELP[kind], dividend, dividend or split, split, split

    @app.callback(
        [Output("portfolio-cash-error", "children"), Output("portfolio-cash-amount", "value"),
         Output("portfolio-changed", "data", allow_duplicate=True)],
        Input("portfolio-cash-save", "n_clicks"),
        [State("portfolio-cash-broker", "value"), State("portfolio-cash-amount", "value"),
         State("portfolio-cash-currency", "value"), State("portfolio-changed", "data")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
        running=[(Output("portfolio-cash-save", "disabled"), True, False)],  # a double click would save twice
    )
    def save_cash(clicks, broker, amount, currency, changed):
        if not clicks:
            raise PreventUpdate
        try:
            with get_scoped_session() as db:
                set_cash(db, broker=broker, currency=currency, **trade_numbers(amount=amount))
        except PortfolioInputError as error:
            return dbc.Alert(str(error), color="danger", className="mb-0"), dash.no_update, dash.no_update
        return None, None, (changed or 0) + 1


def register_transfer_callbacks(app) -> None:
    @app.callback(
        [Output("portfolio-status", "children", allow_duplicate=True),
         Output("portfolio-changed", "data", allow_duplicate=True),
         Output("portfolio-import", "contents")],
        Input("portfolio-import", "contents"), State("portfolio-changed", "data"),
        prevent_initial_call=True, on_error=handle_private_callback_error,
    )
    def import_csv(contents, changed):
        if not contents:
            raise PreventUpdate
        try:
            if not isinstance(contents, str):
                raise PortfolioInputError("Select a CSV file to import.")
            encoded = contents.partition(",")[2]
            if len(encoded) > ((MAX_CSV_BYTES + 2) // 3) * 4:
                raise PortfolioInputError("The CSV file exceeds the 12 MiB size limit.")
            if not encoded:
                raise PortfolioInputError("Select a CSV file to import.")
            rows = read_rows(base64.b64decode(encoded, validate=True))
            # Every symbol is looked up once, whatever the number of its trades
            found = {text: _find_symbol(text) for text in sorted({row["symbol"] for _, row in rows})}
            for _, row in rows:
                row["symbol"] = found[row["symbol"]][0]
            quotes = {symbol: quote for symbol, quote in found.values() if quote}
            with get_scoped_session() as db:
                stored, skipped = import_rows(db, rows, quotes)
        except (PortfolioInputError, binascii.Error, csv.Error) as error:
            # Cleared, so that the corrected file can be chosen again
            return dbc.Alert(f"Nothing was imported. {error}", color="danger", dismissable=True), \
                dash.no_update, None
        unpriced = sorted({symbol for symbol, quote in found.values() if not quote_price(quote)})
        text = f"Trades imported: {stored}. Already known and skipped: {skipped}."
        warnings = []
        for _, row in rows:
            if row["kind"] in ("buy", "sell"):
                _, price = complete_amounts(row["quantity"], row["price"], row["amount"])
                if warning := unusual_price(quotes.get(row["symbol"]), row["symbol"], float(price),
                                            row["currency"], row["traded_on"]):
                    warnings.append(warning)
        if len(warnings) > 5:
            warnings[5:] = [f"{len(warnings) - 5} more trades have unusual prices."]
        if unpriced:
            text += f" No price at the moment for: {', '.join(unpriced)}."
        content = [text, html.Ul([html.Li(line) for line in warnings])] if warnings else text
        return dbc.Alert(content, color="warning" if unpriced or warnings else "success", dismissable=True), \
            (changed or 0) + 1, None

    @app.callback(
        Output("portfolio-download", "data"), Input("portfolio-export", "n_clicks"),
        prevent_initial_call=True, on_error=handle_private_callback_error,
    )
    def export_csv(clicks):
        if not clicks:
            raise PreventUpdate
        with get_scoped_session() as db:
            content = export_trades(list(db.scalars(select(PortfolioTransaction))))
        return {"content": content, "filename": f"portfolio-{date.today().isoformat()}.csv"}

    @app.callback(
        [Output("portfolio-paste-modal", "is_open"), Output("portfolio-paste-text", "value"),
         Output("portfolio-paste-date", "value"), Output("portfolio-paste-preview", "children"),
         Output("portfolio-paste-error", "children"), Output("portfolio-paste-save", "disabled")],
        [Input("portfolio-paste-open", "n_clicks"), Input("portfolio-paste-cancel", "n_clicks")],
        prevent_initial_call=True,
    )
    def open_paste(opened, _cancel):
        if not opened:
            raise PreventUpdate
        return ctx.triggered_id == "portfolio-paste-open", "", date.today().isoformat(), None, None, True

    @app.callback(
        [Output("portfolio-paste-preview", "children", allow_duplicate=True),
         Output("portfolio-paste-error", "children", allow_duplicate=True),
         Output("portfolio-paste-save", "disabled", allow_duplicate=True)],
        Input("portfolio-paste-check", "n_clicks"),
        [State("portfolio-paste-text", "value"), State("portfolio-paste-format", "value"),
         State("portfolio-paste-currency", "value"), State("portfolio-paste-date", "value")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
    )
    def check_paste(clicks, text, form, currency, traded_on):
        if not clicks:
            raise PreventUpdate
        try:
            positions, ignored = read_positions(text)
            if not positions:
                raise PortfolioInputError("No line has a name and two numbers.")
            day = min(date.fromisoformat(traded_on), date.today()) if traded_on else date.today()
            preview = _paste_preview(positions, form, currency, day)
        except (PortfolioInputError, ValueError) as error:
            return None, dbc.Alert(str(error), color="danger", className="mb-0"), True
        note = dbc.Alert(f"Lines without a position, left out: {'; '.join(ignored)}", color="warning",
                         className="mb-0") if ignored else None
        return preview, note, False

    @app.callback(
        [Output("portfolio-paste-modal", "is_open", allow_duplicate=True),
         Output("portfolio-paste-error", "children", allow_duplicate=True),
         Output("portfolio-status", "children", allow_duplicate=True),
         Output("portfolio-changed", "data", allow_duplicate=True)],
        Input("portfolio-paste-save", "n_clicks"),
        [State({"type": "portfolio-paste-symbol", "index": ALL}, "value"),
         State({"type": "portfolio-paste-quantity", "index": ALL}, "value"),
         State({"type": "portfolio-paste-price", "index": ALL}, "value"),
         State("portfolio-paste-format", "value"), State("portfolio-paste-broker", "value"),
         State("portfolio-paste-currency", "value"), State("portfolio-paste-date", "value"),
         State("portfolio-changed", "data")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
        running=[(Output("portfolio-paste-save", "disabled"), True, False)],  # a double click would save twice
    )
    def save_paste(clicks, symbols, quantities, prices, form, broker, currency, traded_on, changed):
        if not clicks or not symbols:
            raise PreventUpdate
        try:
            rows, quotes = [], {}
            for line, (text, quantity, price) in enumerate(zip(symbols, quantities, prices, strict=True), 1):
                if not (text or "").strip():
                    raise PortfolioInputError(f"Line {line}: enter the symbol.")
                symbol, quote = _find_symbol(text)
                if quote:
                    quotes[symbol] = quote
                rows.append((line, {
                    "symbol": symbol, "broker": broker, "kind": "buy", "traded_on": traded_on,
                    **trade_numbers(quantity=quantity, price=price), "currency": currency,
                    "note": "Quantity and price estimated" if form == "gain" else None,
                }))
            with get_scoped_session() as db:
                stored, skipped = import_rows(db, rows, quotes)
        except PortfolioInputError as error:
            return dash.no_update, dbc.Alert(str(error), color="danger", className="mb-0"), \
                dash.no_update, dash.no_update
        status = dbc.Alert(f"Positions saved: {stored}. Already known and skipped: {skipped}.",
                           color="success", dismissable=True)
        return False, None, status, (changed or 0) + 1


def register_date_callbacks(app) -> None:
    @app.callback(
        [Output("portfolio-dates-modal", "is_open"), Output("portfolio-dates-rows", "children"),
         Output("portfolio-dates-error", "children")],
        [Input("portfolio-dates-open", "n_clicks"), Input("portfolio-dates-cancel", "n_clicks")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
    )
    def open_dates(opened, _cancel):
        if ctx.triggered_id != "portfolio-dates-open":
            return False, None, None
        if not opened:
            raise PreventUpdate
        # Needs no prices, so it does not wait for the valuation
        with get_scoped_session() as db:
            assets = {asset.symbol: asset for asset in db.scalars(select(PortfolioAsset))}
            return True, _dates_rows(list(db.scalars(select(PortfolioTransaction))), assets), None

    @app.callback(
        [Output("portfolio-dates-modal", "is_open", allow_duplicate=True),
         Output("portfolio-dates-error", "children", allow_duplicate=True),
         Output("portfolio-status", "children", allow_duplicate=True),
         Output("portfolio-changed", "data", allow_duplicate=True)],
        Input("portfolio-dates-save", "n_clicks"),
        [State({"type": "portfolio-trade-date", "index": ALL}, "value"),
         State({"type": "portfolio-trade-date", "index": ALL}, "id"), State("portfolio-changed", "data")],
        prevent_initial_call=True, on_error=handle_private_callback_error,
        running=[(Output("portfolio-dates-save", "disabled"), True, False)],  # a double click would save twice
    )
    def save_dates(clicks, days, ids, changed):
        if not clicks:
            raise PreventUpdate
        try:
            with get_scoped_session() as db:
                trades = set_trade_dates(db, {item["index"]: day or "" for item, day in zip(ids, days, strict=True)})
                count = len(trades)
                moved = [(t.symbol, float(t.price), t.currency, t.traded_on)
                         for t in trades if t.kind in ("buy", "sell")]
        except PortfolioInputError as error:
            return dash.no_update, dbc.Alert(str(error), color="danger", className="mb-2"), \
                dash.no_update, dash.no_update
        if not count:
            return False, None, dash.no_update, dash.no_update
        # A price far from the market of its new day points to a wrong date
        warnings = [warning for symbol, price, currency, day in moved if (
            warning := unusual_price(market_data.get_live_price(symbol), symbol, price, currency, day))]
        if len(warnings) > 5:
            warnings[5:] = [f"{len(warnings) - 5} more trades have unusual prices."]
        text = f"Dates changed: {count}."
        content = [text, html.Ul([html.Li(line) for line in warnings])] if warnings else text
        return False, None, dbc.Alert(content, color="warning" if warnings else "success", dismissable=True), \
            (changed or 0) + 1
