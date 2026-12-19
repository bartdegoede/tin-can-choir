"""Address checks for a relay to existing conversations. Never start a session."""


def matches_binding(current, saved, *roles):
    """Both ends must still be unique on the original host and project."""
    try:
        for key in ("hostname", "hostId", "project"):
            if not saved[key] or saved[key] != current[key]:
                return False
        for role in roles:
            target = saved["roles"][role]
            if not target["id"] or not target["cwd"] or target != current["roles"][role]:
                return False
            for roster in (saved, current):
                if sum(r["id"] == target["id"] for r in roster["roles"].values()) != 1:
                    return False
        return bool(roles)
    except (KeyError, TypeError, AttributeError):
        return False
