"""Product metrics — computed in the BACKEND from engine data (queue + attempts
+ cost). The engine interface stays raw; the product owns these definitions.
"""
from __future__ import annotations

from app.schemas import CostPoint, Metrics

_RESOLVED_OUTCOMES = {"pr_opened", "merged"}


def _cost_series(cost: dict) -> list[CostPoint]:
    """Cumulative tokens/usd over time from the engine's cost.series rows."""
    pts: list[CostPoint] = []
    tok = 0
    usd = 0.0
    for r in cost.get("series", []):
        tok += int(r.get("tokens", 0) or 0)
        usd = round(usd + float(r.get("usd", 0) or 0), 6)
        pts.append(CostPoint(ts=str(r.get("ts")), cumulative_tokens=tok, cumulative_usd=usd))
    return pts


def compute_metrics(queue: list[dict], attempts: list[dict], cost: dict) -> Metrics:
    fleet_routed = sum(1 for i in queue if i.get("route") == "fleet")
    escalated = sum(1 for i in queue if i.get("route") == "escalate")
    quarantined_numbers = {i["number"] for i in queue if i.get("quarantined")}
    quarantined = len(quarantined_numbers)
    fleet_numbers = {i["number"] for i in queue if i.get("route") == "fleet"}

    # Issues that reached a PR (resolved by an agent).
    resolved_numbers = {
        a["issue_number"] for a in attempts if a.get("outcome") in _RESOLVED_OUTCOMES
    }
    total_resolved = len(resolved_numbers)

    # Zero-touch = resolved by the fleet without a human having to take it over
    # (routed to fleet, reached a PR, never quarantined).
    resolved_zero_touch = len(
        (resolved_numbers & fleet_numbers) - quarantined_numbers
    )
    zero_touch_rate = (resolved_zero_touch / fleet_routed) if fleet_routed else None

    # Cost. Two views, same denominator (resolved issues):
    #  - fully_loaded: total spend = ALL classify cost (incl. escalated issues'
    #    classify spend) + all fix/attempt cost. The pricing number.
    #  - fleet_marginal: fleet-attributable spend = classify cost of FLEET issues
    #    only + attempt cost (attempts only exist for fleet issues). The efficiency
    #    number. Needs per-issue classify cost from /v1/cost.by_issue.
    classify_usd_total = float(cost.get("classify", {}).get("usd", 0) or 0)
    attempts_usd = sum(float(a.get("cost_estimate", 0) or 0) for a in attempts)
    fleet_classify_usd = sum(
        float(r.get("usd", 0) or 0)
        for r in cost.get("by_issue", [])
        if r.get("phase") == "classify" and r.get("issue_number") in fleet_numbers
    )
    total_cost = round(classify_usd_total + attempts_usd, 6)
    fleet_cost = round(fleet_classify_usd + attempts_usd, 6)
    fully_loaded = round(total_cost / total_resolved, 6) if total_resolved else None
    fleet_marginal = round(fleet_cost / total_resolved, 6) if total_resolved else None

    # Lower-bound "fleet issues that needed a human": fleet-routed issues that ended
    # quarantined. NOT a clean classifier-false-positive measure (see schema note).
    fleet_quarantined = len(fleet_numbers & quarantined_numbers)
    fleet_needs_human_rate = (fleet_quarantined / fleet_routed) if fleet_routed else None

    return Metrics(
        resolved_zero_touch=resolved_zero_touch,
        total_resolved=total_resolved,
        zero_touch_rate=zero_touch_rate,
        fully_loaded_cost_per_resolved_usd=fully_loaded,
        fleet_marginal_cost_per_resolved_usd=fleet_marginal,
        fleet_needs_human_rate=fleet_needs_human_rate,
        fleet_routed=fleet_routed,
        escalated=escalated,
        quarantined=quarantined,
        total_cost_usd=total_cost,
        fleet_cost_usd=fleet_cost,
        cost_series=_cost_series(cost),
    )
