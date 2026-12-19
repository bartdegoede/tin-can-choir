"""Describe recorded executions. No quality judgments, ranking or routing."""


def model_history(rows):
    """Group (provider, reported model, terminal state) tuples by observed identity."""
    totals = {}
    for provider, model, state in rows:
        if state not in ("ok", "failed", "expired"):
            continue
        key = (provider or None, model or None)
        row = totals.setdefault(key, dict(provider=key[0], model=key[1], ok=0, failed=0, expired=0))
        row[state] += 1
    return list(totals.values())
