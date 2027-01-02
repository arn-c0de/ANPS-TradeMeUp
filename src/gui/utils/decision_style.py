"""Colors of trading decisions and risk scores, the same in every tab."""

_DECISION_COLORS = {"buy": "success", "sell": "danger"}


def decision_color(decision: str | None) -> str:
    """Bootstrap color of a decision; gray for hold and anything unknown."""
    return _DECISION_COLORS.get(decision, "secondary")


def risk_color(risk_score: float | None) -> str:
    """Bootstrap color of a risk score from 0 to 1; gray if it is missing, which is not a risk of zero."""
    if risk_score is None:
        return "secondary"
    return "danger" if risk_score > 0.7 else "warning" if risk_score > 0.4 else "success"
