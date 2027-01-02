"""Building blocks for forms and filters, the same in every tab."""
import dash_bootstrap_components as dbc
from dash import html

# Properties of a control that keeps its value in this browser
SAVED_IN_BROWSER = {"persistence": True, "persistence_type": "local"}


def labeled_field(label: str, component, *below, **column) -> dbc.Col:
    """Column with a control, its label above and optional elements below.

    ``column`` takes the properties of the column, such as ``width``, ``md`` and ``className``.
    """
    return dbc.Col([html.Label(label, htmlFor=component.id, className="field-label"), component, *below], **column)


def confirm_modal(modal_id: str, title, body: list, *, confirm: str, confirm_id: str, cancel_id: str,
                  color: str = "danger") -> dbc.Modal:
    """Dialog that asks before an action: Cancel, and a button named after the action."""
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle(title)),
        dbc.ModalBody(body),
        dbc.ModalFooter([
            dbc.Button("Cancel", id=cancel_id, color="secondary", className="me-2"),
            dbc.Button(confirm, id=confirm_id, color=color),
        ]),
    ], id=modal_id, is_open=False)
