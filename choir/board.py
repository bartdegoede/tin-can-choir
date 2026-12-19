"""What is happening: one snapshot shared by `status`, `board` and capabilities.

Capacity is shown only as the provider reported it. When nothing was
reported, the snapshot says so instead of guessing.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from .crew import Crew
from .identity import PRODUCT_NAME, TAGLINE
from .store import Store

NOT_REPORTED = "not reported by provider"
LANE_METERED = "remote, metered (billed by the gateway)"
LANE_LOCAL = "local subscription"
LANE_OFFLINE = "offline demo"


def lane_label(provider: str, features: dict | None) -> tuple[str, bool]:
    """(label, metered) from a provider's detect() features; both default False."""
    f = features or {}
    if f.get("metered") or f.get("remote"):
        return LANE_METERED, True
    return (LANE_OFFLINE if provider == "offline" else LANE_LOCAL), False

PRIME_RADIANT_CREDIT = {
    "text": '"Model Capabilities" by Prime Radiant',
    "site": "https://primeradiant.com/model-capabilities/",
    "license": "CC BY 4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
}


def snapshot(crew: Crew, store: Store, *, turns: int = 15, failures: int = 10,
             features: dict[str, dict] | None = None) -> dict:
    """``features`` maps agent name -> ProviderStatus.features. Agents missing
    from it fall back to what crew.toml says (a gateway provider is metered)."""
    features = features or {}
    holds = store.holds()
    counts = store.counts()
    agents = []
    for name, a in crew.agents.items():
        running = store.running_turn(name)
        recent = store.turns(name, limit=20)
        last_model = next((t for t in recent if t.model), None)
        reported = next((t for t in recent if t.usage), None)
        fails = store.failures(name, limit=50)
        c = counts.get(name, {})
        lapsed = bool(running and running.lease_until <= store.now())
        feats = features.get(name)
        if feats is None:
            feats = {"metered": a.metered, "remote": a.metered}
        lane, metered = lane_label(a.provider, feats)
        agents.append({
            "name": name, "provider": a.provider, "metered": metered,
            "api_key_env": a.api_key_env if metered else None,   # the NAME only
            "model": a.model, "model_source": "crew.toml" if a.model else "CLI default",
            "effort": a.effort,
            "lane": lane,
            "state": ("held" if name in holds else "lease expired" if lapsed
                      else "running" if running else "idle"),
            "lease_lapsed": lapsed,
            "running_turn": running.id if running else None,
            "lease_until": running.lease_until if running else None,
            "held": holds.get(name),
            "unread": c.get("unread", 0), "in_turn": c.get("in_turn", 0),
            "done": c.get("done", 0),
            "last_model": last_model.model if last_model else None,
            "usage": reported.usage if reported else None,
            "usage_turn": reported.id if reported else None,
            "capacity": NOT_REPORTED,
            "turns": len(recent), "failures": len(fails),
            "last_failure": fails[0].kind if fails else None,
        })
    you = counts.get("you", {})
    return {
        "product": PRODUCT_NAME,
        "home": crew.home.name,
        "agents": agents,
        "you_unread": you.get("unread", 0),
        "open_briefs": [{"id": m.id, "agent": m.recipient, "sender": m.sender,
                         "preview": m.preview(),
                         "asked": [c.recipient for c in store.delegations(m.id, m.recipient)]}
                        for m in store.open_briefs()],
        "turns": [t.as_dict() for t in store.turns(limit=turns)],
        "failures": [f.as_dict() for f in store.failures(limit=failures)],
        "late": store.events(limit=10, kind="late_complete"),
        "unknowns": [
            "Remaining subscription capacity is not reported by any provider CLI here; "
            "a quota failure is the first sign it ran out.",
            "Usage is shown exactly as the provider reported it for a turn, or not at all.",
            "A detected CLI does not prove that your account can use a given model.",
        ],
    }


def observed(snap: dict) -> dict:
    """The per-agent facts choir.capabilities joins with the evidence sheet."""
    return {a["name"]: {"turns": a["turns"], "failures": a["failures"],
                        "failure": a["last_failure"], "usage": a["usage"],
                        "model": a["last_model"], "held": bool(a["held"])}
            for a in snap["agents"]}


def render_text(snap: dict) -> str:
    out = [f"{snap['product']} — crew in {snap['home']}/"]
    for a in snap["agents"]:
        model = a["model"] or "CLI default"
        line = f"  {a['name']:<14} {a['provider']:<10} {a['state']:<8} unread {a['unread']}"
        if a["in_turn"]:
            line += f", in turn {a['in_turn']}"
        out.append(line + f"   model: {model}   lane: {a['lane']}")
        if a["metered"]:
            out.append("      each turn is billed by the gateway; used only because crew.toml "
                       "assigns it, never as a fallback"
                       + (f"; key read from ${a['api_key_env']}" if a.get("api_key_env") else ""))
        if a["lease_lapsed"]:
            out.append(f"      turn {a['running_turn']} lease expired at {a['lease_until']} with "
                       "no report back (lost acknowledgment?). The next `choir run` marks it "
                       "expired and returns its mail to unread.")
        elif a["running_turn"]:
            out.append(f"      running {a['running_turn']} (lease until {a['lease_until']})")
        if a["held"]:
            h = a["held"]
            reset = f", provider said reset at {h['reset_at']}" if h.get("reset_at") else \
                ", no reset time reported"
            out.append(f"      HELD after {h['kind']} failure{reset}. "
                       f"Resume with: choir resume {a['name']}")
        usage = json.dumps(a["usage"]) if a["usage"] else NOT_REPORTED
        out.append(f"      capacity: {a['capacity']}; last usage: {usage}")
    out.append(f"  you: {snap['you_unread']} unread (see `choir inbox you`)")
    if snap.get("open_briefs"):
        out.append("Waiting for a final reply (the agent delegated and answers when ready):")
        for b in snap["open_briefs"][:8]:
            out.append(f"  {b['id']} {b['agent']} asked {', '.join(b['asked'])}: {b['preview']}")
    if snap["turns"]:
        out.append("Recent turns:")
        for t in snap["turns"][:8]:
            out.append(f"  {t['id']} {t['agent']:<12} {t['state']:<8} "
                       f"{len(t['message_ids'])} msg  model: {t['model'] or 'not reported'}")
    if snap["failures"]:
        out.append("Failures:")
        for f in snap["failures"][:5]:
            out.append(f"  {f['id']} {f['agent']} {f['kind']} turn {f['turn_id']}: {f['detail']}")
    for e in snap["late"][:3]:
        out.append(f"  late result for {e['turn_id']} ({e['agent']}): {e['detail']}")
    out.append("Not known:")
    out += [f"  - {u}" for u in snap["unknowns"]]
    return "\n".join(out)


def _css() -> str:
    path = Path(__file__).with_name("board_style.css")
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return ("body{font-family:system-ui,sans-serif;margin:1.5rem;background:#221c15;color:#f3e9d2}"
            "a{color:#f0b429}table{border-collapse:collapse}td,th{padding:.25rem .5rem;"
            "border-bottom:1px solid #4a4036;text-align:left}.failure{color:#e06c5a}")


def _credit_html(credit: dict | None) -> str:
    c = credit or PRIME_RADIANT_CREDIT
    e = html.escape
    return (f'<p>Model evidence: <a href="{e(c["site"])}">{e(c["text"])}</a>, '
            f'<a href="{e(c["license_url"])}">{e(c["license"])}</a>. '
            "Run <code>choir capabilities</code> to see it next to this crew. "
            "It is evidence for your agents' choices, not a router.</p>")


def render_html(snap: dict, *, credit: dict | None = None, generated_at: str = "") -> str:
    e = lambda v: html.escape("" if v is None else str(v))
    cards = []
    for a in snap["agents"]:
        cls = " ".join(x for x in ("agent", a["state"], "metered" if a["metered"] else "") if x)
        tag = ' <span class="metered-tag">remote, metered</span>' if a["metered"] else ""
        held = ""
        if a["held"]:
            h = a["held"]
            held = (f'<p class="held">Held after a <span class="kind">{e(h["kind"])}</span> '
                    f'failure. Reset time: {e(h.get("reset_at") or "not reported")}. '
                    f'Resume with <code>choir resume {e(a["name"])}</code>.</p>')
        run = (f'<p class="running">Running turn <span class="id">{e(a["running_turn"])}</span>'
               f" until {e(a['lease_until'])}</p>" if a["running_turn"] else "")
        usage = e(json.dumps(a["usage"])) if a["usage"] else NOT_REPORTED
        cards.append(
            f'<section class="{cls}"><h3>{e(a["name"])}{tag}</h3>'
            f'<p>{e(a["provider"])} · {e(a["lane"])} · model: {e(a["model"] or "CLI default")} · '
            f'<span class="state">{e(a["state"])}</span></p>'
            f'<p><span class="unread">{e(a["unread"])} unread</span>'
            f' · {e(a["in_turn"])} in turn · {e(a["done"])} done</p>{run}{held}'
            f'<p class="capacity">Capacity: {e(a["capacity"])}. Last usage: {usage}</p></section>')
    turn_rows = "".join(
        f'<tr class="turn"><td class="id">{e(t["id"])}</td><td>{e(t["agent"])}</td>'
        f'<td class="state">{e(t["state"])}</td><td class="num">{len(t["message_ids"])}</td>'
        f'<td>{e(t["model"] or "not reported")}</td><td>{e(t["started_at"])}</td></tr>'
        for t in snap["turns"]) or '<tr><td colspan="6">No turns yet.</td></tr>'
    fail_rows = "".join(
        f'<tr class="failure"><td class="id">{e(f["id"])}</td><td>{e(f["agent"])}</td>'
        f'<td class="kind">{e(f["kind"])}</td><td class="id">{e(f["turn_id"])}</td>'
        f'<td>{e(f["detail"])}</td><td>{e(f["reset_at"] or "")}</td></tr>'
        for f in snap["failures"]) or '<tr><td colspan="6">No failures recorded.</td></tr>'
    unknowns = "".join(f"<li>{e(u)}</li>" for u in snap["unknowns"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(snap['product'])} — board</title>
<style>{_css()}</style></head>
<body><main class="board">
<header><h1>{e(snap['product'])}</h1><p>{e(TAGLINE)}</p>
<p>Static snapshot{(' taken ' + e(generated_at)) if generated_at else ''}. Run <code>choir board --html</code> again to refresh.</p></header>
<h2>Crew</h2>
{''.join(cards)}
<p>Waiting for you: <span class="unread">{e(snap['you_unread'])} unread</span> (<code>choir inbox you</code>).</p>
<table><caption>Recent turns</caption>
<thead><tr><th>Turn</th><th>Agent</th><th>State</th><th>Messages</th><th>Model (as reported)</th><th>Started</th></tr></thead>
<tbody>{turn_rows}</tbody></table>
<table><caption>Failures</caption>
<thead><tr><th>ID</th><th>Agent</th><th>Kind</th><th>Turn</th><th>Detail</th><th>Reset</th></tr></thead>
<tbody>{fail_rows}</tbody></table>
<h2>What this page cannot tell you</h2><ul>{unknowns}</ul>
<footer class="credit">{_credit_html(credit)}</footer>
</main></body></html>
"""
