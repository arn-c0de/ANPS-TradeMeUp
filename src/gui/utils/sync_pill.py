"""Top bar: state of the data that is shared with other computers."""
from dash import html

from src.gui.utils.icons import icon_text
from src.gui.utils.time_format import local_time
from src.models.database import utc_now
from src.services.sync_status import SyncStatus


def sync_pill(status: SyncStatus | None) -> html.Div | None:
    """Top bar: when the data was last saved for the other computer, red if that fails."""
    if status is None:
        return None
    if status.problem:
        return html.Div(icon_text("database", "Sync problem"), className="status-pill text-danger", title=status.problem)
    saved = local_time(status.saved) if status.saved else None
    if saved is None:
        text = "Not saved yet"
    else:
        text = f"Saved {saved:%H:%M}" if saved.date() == local_time(utc_now()).date() else f"Saved {saved:%d %b %H:%M}"
    return html.Div(icon_text("database", f"{status.name} active · {text}"), className="status-pill",
                    title=f"Last saved by {status.saved_by or 'nobody'}. Other computers can continue from there "
                          "after TradeMeUp is stopped here.")
