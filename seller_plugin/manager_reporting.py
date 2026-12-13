"""Exact receipt aggregation adapted from the reference guest-agent ledger."""
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from datetime import timedelta
from django.db.models import Avg, Count, IntegerField
from django.db.models.functions import Cast
from django.utils import timezone

from .manager_contract import INTERESTS, OBJECTIONS

from .manager_sources import TOKEN_FIELDS, usage
from .models import ManagerAttempt, ManagerEvent, ManagerTurn


def summarize(rows):
    counts=Counter(); totals={k:0 for k in TOKEN_FIELDS}; coverage={k:0 for k in TOKEN_FIELDS}
    known=0; cost=Decimal(0); unknown_cost=0; usage_unknown=0
    durations=[]; contexts=[]
    with localcontext() as ctx:
        ctx.prec=64
        for row in rows:
            counts[row.status]+=1
            u=usage(row.usage)
            if u:
                for key,n in u.items():
                    if n is not None:totals[key]+=n;coverage[key]+=1
            else:usage_unknown+=1
            if row.kind=="api":
                if row.cost_usd is None:unknown_cost+=1
                else:cost+=row.cost_usd;known+=1
            if row.duration_ms is not None:durations.append(row.duration_ms)
            contexts.append(row.context_bytes)
    return {"attempts":sum(counts.values()),"statuses":dict(counts),
            "usage":{k:totals[k] if coverage[k] else None for k in TOKEN_FIELDS},
            "usageCoverage":coverage,"usageUnknown":usage_unknown,
            "apiCostUsd":format(cost,"f") if known else None,"apiCostReceipts":known,
            "apiCostUnknown":unknown_cost,"avgDurationMs":round(sum(durations)/len(durations)) if durations else None,
            "avgContextBytes":round(sum(contexts)/len(contexts)) if contexts else None}


def guest_topics(events, source):
    allowed = {"capability_interest": INTERESTS, "objection": OBJECTIONS}
    counts = {kind: {} for kind in allowed}
    events = events.filter(mode="guest", kind__in=allowed.keys())
    if source:
        events = events.filter(details__source=source)
    records = events.values("kind", "details__category").annotate(count=Count("event_id"))
    for row in records:
        kind = row["kind"]
        category = row["details__category"]
        if isinstance(category, str) and category in allowed[kind]:
            counts[kind][category] = row["count"]
    return counts


def filtered_report(period, mode="", traffic="", source="", *, include_history=True):
    if period not in ("today","30days","90days","all"):
        raise ValueError("invalid_period")
    if mode not in ("","guest","member","diagnostic") or traffic not in ("","public","test"):
        raise ValueError("invalid_filter")
    rows=ManagerAttempt.objects.all()
    events=ManagerEvent.objects.all()
    if period!="all":
        days={"today":1,"30days":30,"90days":90}[period]
        first=timezone.localdate()-timedelta(days=days-1)
        rows=rows.filter(started_at__date__gte=first)
        events=events.filter(created_at__date__gte=first)
    if mode:rows=rows.filter(mode=mode);events=events.filter(mode=mode)
    if traffic:rows=rows.filter(origin=traffic);events=events.filter(origin=traffic)
    if source:
        rows=rows.filter(source=source)
        if mode=="diagnostic":
            events=events.filter(details__source=source)
    diagnostics = events.filter(mode="diagnostic", kind="source_overview")
    if source:
        diagnostics = diagnostics.filter(details__source=source)
    diagnostic_groups = diagnostics.values("details__source", "details__state").annotate(
        count=Count("event_id"),
        mean_ms=Avg(Cast("details__durationMs", IntegerField())),
    ).order_by("details__source", "details__state")
    source_diagnostics = [
        {"source": row["details__source"], "state": row["details__state"], "count": row["count"],
         "avgDurationMs": round(row["mean_ms"], 3) if row["mean_ms"] is not None else None}
        for row in diagnostic_groups
    ]
    # Bound reporting materialization; do not silently truncate a monetary sum.
    if rows.count()>100000:raise ValueError("report_window_too_large")
    groups=defaultdict(list)
    for row in rows.iterator(chunk_size=1000):
        groups[(row.source,row.kind,row.model,row.effort,row.mode,row.origin,row.purpose)].append(row)
    keys=("source","kind","model","effort","mode","origin","purpose")
    result=[dict(zip(keys,k),**summarize(v)) for k,v in sorted(groups.items())]
    summary=summarize(r for values in groups.values() for r in values)
    event_counts={x["kind"]:x["n"] for x in events.values("kind").annotate(n=Count("event_id"))}
    history=ManagerTurn.objects.all()
    if period!="all":history=history.filter(created_at__date__gte=first)
    if mode:history=history.filter(mode=mode)
    if traffic:history=history.filter(origin=traffic)
    if source:history=history.filter(attempts__source=source).distinct()
    report = {"period": period, "mode": mode, "origin": traffic, "source": source,
              "summary": summary, "groups": result, "events": event_counts,
              "guestTopics": guest_topics(events, source), "historyCount": history.count(),
              "sourceDiagnostics": source_diagnostics}
    if include_history:
        report["latest"] = [
            {"id": str(turn.id), "mode": turn.mode, "question": turn.question, "answer": turn.answer,
             "status": turn.status, "createdAt": turn.created_at.isoformat()}
            for turn in history.order_by("-created_at")[:50]
        ]
    return report
