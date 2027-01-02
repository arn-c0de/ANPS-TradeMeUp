"""Names of event types for display."""


def event_name(event_type: str | None) -> str:
    """"product_launch" as "Product launch", "m_and_a" as "M&A"."""
    label = str(event_type or "unknown").replace("_and_", "&").replace("_", " ")
    # Short ones are abbreviations such as M&A and IPO
    return label.upper() if len(label) <= 3 else label[0].upper() + label[1:]
