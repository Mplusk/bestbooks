"""Predicates understood by the formal scene validator."""

FORMAL_PREDICATES = frozenset(
    {
        "status",
        "health",
        "location",
        "owner",
        "holder",
        "lost",
        "holds_clue",
        "knows",
        "inferred",
        "revealed",
        "belief",
        "opened",
        "resolved",
        "exception",
        "ability",
        "decorative_detail",
    }
)
