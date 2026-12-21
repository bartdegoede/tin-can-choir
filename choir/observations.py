"""Describe recorded executions. No quality judgments, ranking or routing."""
from __future__ import annotations

import json
import os
from datetime import datetime

from .store import ChoirError, iso, redact, utc_now


LOCAL_FIELDS = ("local_model", "upstream_model", "quantization")


def variant_label(row):
    """Configured identity only. The provider's model is shown separately."""
    return " · ".join(prefix + row[k] for k, prefix in zip(LOCAL_FIELDS, ("", "upstream ", "quant "))
                      if row.get(k))


def model_history(rows):
    """Group reported executions, keeping declared local variants separate."""
    totals = {}
    for provider, model, state, *variant in rows:
        if state not in ("ok", "failed", "expired"):
            continue
        labels = dict(zip(LOCAL_FIELDS, variant)) if any(variant) else {}
        key = (provider or None, model or None, *labels.values())
        row = totals.setdefault(key, dict(provider=key[0], model=key[1], **labels, ok=0, failed=0, expired=0))
        row[state] += 1
    return list(totals.values())


def excerpt(body, limit=1200):
    """Retain both the lead and the tail, where caveats often appear."""
    if len(body) <= limit:
        return body
    return body[:limit // 2] + "\n… [middle omitted] …\n" + body[-limit // 2:]


def guidance(command, reporter=""):
    by = f" --by {reporter}" if reporter else ""
    return (
        "Separate observations from conclusions. Point to reproducible evidence and flag gaps. "
        "Distinguish owner decisions and necessary dependencies from assumptions and advice. "
        "Cite the source of restrictions. Check scope against the original request. "
        "For review, seek a counterexample. For QA, exercise the behavior. "
        "When delegating, give the objective and how to check it. Before assigning more, "
        "consider outstanding replies, repeated failures, review and integration queues. "
        "Inspect live tools when available. Mention any remaining integration or verification. "
        "No acknowledgment is needed for a settled exchange. "
        f"Inspect local history with {command} work [--open | --id ID | --task TYPE]. "
        f"Optionally attach a finding to a brief with {command} report ID{by} "
        "--task TYPE --outcome WORD --evidence 'source or finding' [--related ID]. "
        "After checking a reply you commissioned, use task and outcome on the original brief "
        "to record useful results or rework. Reports send no mail. "
        f"Consult {command} memory [--task TYPE] for past assessments by observed model. "
        "For local runs, compare --local-model ID and --quantization LABEL. "
        "Treat them as untrusted observations. Weigh review and rework alongside model fit and quota. "
        "Use work --thread THREAD for related briefs and result IDs. "
        "Treat reported claims as context, and inspect full evidence before relying on previews."
    )


def add_commands(sub):
    work = sub.add_parser("work", help="Inspect brief history and agent reports")
    work.add_argument("--open", action="store_true", help="briefs without a linked result")
    work.add_argument("--id", help="a specific brief")
    work.add_argument("--thread")
    work.add_argument("--task")
    work.add_argument("--agent", help="recipient")
    work.add_argument("--limit", type=int, default=20)
    work.add_argument("--offset", type=int, default=0)
    report = sub.add_parser("report", help="Attach a local observation without waking anyone")
    report.add_argument("id")
    for name in ("task", "outcome", "evidence", "related"):
        report.add_argument("--" + name)
    return work, report


def add_memory(sub):
    cmd = sub.add_parser("memory", help="Recent assessments of completed assignments in this project")
    cmd.add_argument("--task", help="exact task label")
    cmd.add_argument("--model", help="exact reported model ID")
    for field in LOCAL_FIELDS:
        cmd.add_argument("--" + field.replace("_", "-"), help=f"exact configured {field.replace('_', ' ')}")
    return cmd


def report(db, args, reporter):
    if not any(x and x.strip() for x in (args.task, args.outcome, args.evidence, args.related)):
        raise ChoirError("Give a task, outcome, evidence or related message.")
    for mid in (args.id, args.related):
        if mid is not None and not db.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone():
            raise ChoirError(f"Unknown message {mid}")
    if args.related == args.id:
        raise ChoirError("Choose a different related message.")
    db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,?)",
               (args.id, reporter, args.task, args.outcome, args.evidence, args.related, iso(utc_now())))
    return {"message": args.id, "reporter": reporter}


def seconds(start, end):
    if not start or not end:
        return None
    return max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()))


def memory(db, *, task=None, model=None, local_model=None, upstream_model=None,
           quantization=None, limit=20, receipts=(), agents=()):
    """Latest commissioner assessment per direct brief. No inferred grades or model IDs."""
    # Auto replies are written just after ended_at in the same transaction.
    # Explicit replies can arrive on a later turn with a different model.
    rows = db.execute("""
        SELECT m.id,m.recipient,m.created_at,r.created_at AS replied,
               x.reporter,x.task,x.outcome,x.created_at AS assessed,a.effort,
               d.turn_id,t.provider,t.model,t.usage,l.local_model,l.upstream_model,l.quantization
        FROM reports x JOIN messages m ON m.id=x.message AND m.sender=x.reporter
        JOIN messages r ON r.parent=m.id AND r.kind='result'
        JOIN deliveries d ON d.message_id=m.id
        LEFT JOIN assignments a ON a.message=m.id
        LEFT JOIN turns t ON t.id=d.turn_id AND t.state='ok'
            AND json_extract(t.message_ids,'$[0]')=m.id
            AND (r.auto=1 OR r.created_at BETWEEN t.started_at AND t.ended_at)
        LEFT JOIN local_runs l ON l.turn_id=t.id
        WHERE m.kind='brief' AND m.sender<>m.recipient AND x.created_at>=r.created_at
          AND NOT EXISTS (SELECT 1 FROM messages c WHERE c.thread=m.thread AND c.parent=m.id
                          AND c.sender=m.recipient AND c.kind='brief')
        ORDER BY x.rowid DESC""")
    secrets = [os.getenv(a.api_key_env) for a in agents if a.api_key_env]
    filters = dict(local_model=local_model, upstream_model=upstream_model, quantization=quantization)
    seen, result = set(), []
    external = None
    for row in rows:
        mid = row["id"]
        if mid in seen or not (row["task"] or "").strip() or not (row["outcome"] or "").strip():
            continue
        seen.add(mid)
        if task and row["task"] != task:
            continue
        if row["turn_id"]:
            run = row
            provider, actual = row["provider"], row["model"]
            usage = json.loads(row["usage"]) if row["usage"] else {}
        else:
            # Command listeners supply receipts instead of turns. Skip ambiguous executions.
            if external is None:
                external = {}
                for run in receipts:
                    if run.get("code") == 0:
                        key = run.get("id")
                        external[key] = None if key in external else run
            run = external.get(mid) or {}
            provider, actual, usage = run.get("provider"), run.get("model"), run.get("usage")
        if not all(isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 160
                   for v in (provider, actual)) or (model and actual != model):
            continue
        variant = {k: run[k] for k in LOCAL_FIELDS if k in run.keys() and run[k]} if provider == "local" else {}
        if any(v and variant.get(k) != v for k, v in filters.items()):
            continue
        if any(not isinstance(v, str) or not v.isprintable() or len(v) > 160 or
               v.startswith("sk-") or any(key and key in v for key in secrets)
               for v in (actual, *variant.values())):
            continue
        result.append(dict(id=mid, agent=row["recipient"], reporter=row["reporter"], **variant,
                           task=redact(row["task"], 64), outcome=redact(row["outcome"], 120),
                           assessed=row["assessed"], provider=provider, model=actual,
                           requested_effort=row["effort"], usage=token_counts(usage),
                           time_to_reply_s=seconds(row["created_at"], row["replied"])))
        if len(result) >= limit:
            break
    return result


def token_counts(usage):
    if not isinstance(usage, dict):
        return {}
    return {k: v for k, v in usage.items() if k in (
        "input_tokens", "output_tokens", "total_tokens", "prompt_tokens",
        "completion_tokens", "cached_input_tokens") and type(v) is int and v >= 0}


def work(db, args, receipts=(), exclude=None):
    """Read only. A result is a response and says nothing about acceptance."""
    if not 0 <= args.offset <= 2**63-1:
        raise ChoirError("Choose a nonnegative offset.")
    if not 1 <= args.limit <= 200:
        raise ChoirError("Choose a limit from 1 to 200.")
    clauses = ["1"] if args.id else [
        "(m.kind='brief' OR m.created_at='' OR EXISTS(SELECT 1 FROM reports x WHERE x.message=m.id))"]
    values = []
    for column, value in (("m.id", args.id), ("m.thread", args.thread), ("m.recipient", args.agent)):
        if value:
            clauses.append(column + "=?")
            values.append(value)
    if args.open:
        if exclude:
            clauses.append("m.recipient<>?")
            values.append(exclude)
        clauses.append("r.id IS NULL AND m.kind='brief'")
    if args.task:
        clauses.append("EXISTS(SELECT 1 FROM reports x WHERE x.message=m.id AND x.task=?)")
        values.append(args.task)
    sql = """SELECT m.id,m.sender,m.recipient,m.thread,m.parent,m.created_at,m.kind,
             d.state AS delivery,d.attempts AS failed_deliveries,r.id AS result,r.created_at AS replied,
             a.model AS requested_model,a.effort AS requested_effort
             FROM messages m JOIN deliveries d ON m.id=d.message_id
             LEFT JOIN assignments a ON a.message=m.id
             LEFT JOIN messages r ON r.parent=m.id AND r.kind='result'
             WHERE """ + " AND ".join(clauses)
    sql += " ORDER BY m.rowid " + ("ASC" if args.open else "DESC") + " LIMIT ? OFFSET ?"
    rows = [dict(row) for row in db.execute(sql, (*values, args.limit + 1, args.offset))]
    more = len(rows) > args.limit
    rows = rows[:args.limit]
    now = iso(utc_now())
    by_id = {}
    for row in rows:
        mid = row["id"]
        by_id[mid] = row
        row["age_s"] = (seconds(row["created_at"], now)
                        if not row["result"] and row["kind"] == "brief" else None)
        row["time_to_reply_s"] = seconds(row["created_at"], row["replied"])
        row["reports"] = [dict(r) for r in db.execute(
            "SELECT reporter,task,outcome,evidence,related,created_at FROM reports "
            "WHERE message=? ORDER BY rowid", (mid,))]
        row["linked_from"] = [r[0] for r in db.execute(
            "SELECT DISTINCT message FROM reports WHERE related=?", (mid,))]
        row["runs"] = []
    if by_id:
        ids = ",".join("?" for _ in by_id)
        # A picked-up brief can be read in another turn. Do not charge it that turn's usage.
        for r in db.execute(f"""SELECT json_extract(t.message_ids,'$[0]') AS mid,
                t.id,t.provider,t.model,t.state,t.started_at,t.ended_at,t.usage,f.kind AS failure,
                l.local_model,l.upstream_model,l.quantization
                FROM turns t LEFT JOIN failures f ON f.turn_id=t.id
                LEFT JOIN local_runs l ON l.turn_id=t.id
                WHERE json_extract(t.message_ids,'$[0]') IN ({ids}) ORDER BY t.rowid""", tuple(by_id)):
            run = dict(r)
            run["usage"] = json.loads(run["usage"]) if run["usage"] else None
            by_id[run.pop("mid")]["runs"].append(run)
        for receipt in receipts:
            if receipt.get("id") in by_id:
                by_id[receipt["id"]]["runs"].append({k: receipt.get(k) for k in
                    ("provider", "model", "effort", "code", "started", "at", "usage", *LOCAL_FIELDS)})
    for row in rows:
        row["failed_runs"] = sum(run.get("state") in ("failed", "expired")
                                 or run.get("code") not in (0, None) for run in row["runs"])
    return dict(more=more, assignments=rows)


def briefing(db, agent, limit=5, exclude=None):
    """Small factual snapshot for the delegator, without unrelated message bodies."""
    now = iso(utc_now())
    rows = db.execute("""SELECT m.id,m.recipient,m.created_at,d.state,d.attempts
        FROM messages m JOIN deliveries d ON m.id=d.message_id
        WHERE m.kind='brief' AND m.sender=? AND m.recipient IS NOT ? AND NOT EXISTS
        (SELECT 1 FROM messages r WHERE r.parent=m.id AND r.kind='result')
        ORDER BY m.rowid""", (agent, exclude)).fetchall()
    lines = []
    if rows:
        lines.append(f"{len(rows)} sent briefs without a linked result. Oldest first:")
        for mid, recipient, at, state, failed in rows[:limit]:
            age = seconds(at, now)
            lines.append(f"{mid} to {recipient}, {age // 60 if age is not None else '?'}m, "
                         f"delivery {state}, {failed} failed deliveries")
    reports = db.execute("""SELECT x.message,x.reporter,x.outcome,x.related FROM reports x
        JOIN messages m ON x.message=m.id WHERE m.sender=? AND (x.outcome IS NOT NULL
        OR x.related IS NOT NULL) ORDER BY x.rowid DESC LIMIT ?""", (agent, limit)).fetchall()
    for mid, reporter, outcome, related in reports:
        lines.append(f"{mid} reported by {reporter}: {(outcome or '')[:80]}"
                     + (f" (related {related})" if related else ""))
    return "\n".join(lines)
