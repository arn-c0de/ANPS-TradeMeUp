"""Kinds of events: icon, name and order of importance."""

# kind: (icon, name); the first ones take the few lines of a day in the month
KINDS = {
    "central_bank": ("landmark", "Central banks"),
    "economy": ("chart-column", "Economic data"),
    "earnings": ("coins", "Earnings"),
    "holiday": ("calendar-off", "Exchange holidays"),
    "expiry": ("layers", "Options expiry"),
    "signal": ("trending-up", "Recommendations"),
    "strategy": ("lightbulb", "Strategy days"),
    "prediction": ("target", "Ending predictions"),
    "news": ("newspaper", "Important news"),
    "day_trading": ("zap", "Day trading times"),
}
ORDER = {kind: position for position, kind in enumerate(KINDS)}

# Ready-made choices: name, kinds
PRESETS = {
    "all": ("Everything", tuple(KINDS)),
    "day": ("Day trading", ("central_bank", "economy", "holiday", "expiry", "signal", "day_trading")),
    "strategies": ("Strategies", ("signal", "strategy", "day_trading")),
    "companies": ("Companies", ("earnings", "signal", "prediction", "news")),
}
