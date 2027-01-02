"""Kinds of events: icon, name and order of importance."""

# kind: (icon, name); the first ones take the few lines of a day in the month
KINDS = {
    "central_bank": ("landmark", "Central banks"),
    "economy": ("chart-column", "Economic data"),
    "earnings": ("coins", "Earnings"),
    "holiday": ("calendar-off", "Exchange holidays"),
    "expiry": ("layers", "Options expiry"),
    "strategy": ("lightbulb", "Strategy days"),
    "prediction": ("target", "Ending predictions"),
    "news": ("newspaper", "Important news"),
}
ORDER = {kind: position for position, kind in enumerate(KINDS)}
