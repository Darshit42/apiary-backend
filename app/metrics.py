"""Product metrics — computed in the BACKEND from engine data (queue + attempts
+ cost). The engine interface stays raw; the product owns these definitions.
"""
from __future__ import annotations

from app.schemas import Metrics

_RESOLVED_OUTCOMES = {"pr_opened", "merged"}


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

    # Cost: classify spend + per-attempt fix cost.
    classify_usd = float(cost.get("classify", {}).get("usd", 0) or 0)
    attempts_usd = sum(float(a.get("cost_estimate", 0) or 0) for a in attempts)
    total_cost = round(classify_usd + attempts_usd, 6)
    cost_per_resolved = round(total_cost / total_resolved, 6) if total_resolved else None

    # False positive = classifier routed to fleet (judged suitable) but it ended
    # quarantined (needs human). Of fleet-routed issues, the quarantined fraction.
    fleet_quarantined = len(fleet_numbers & quarantined_numbers)
    false_positive_rate = (fleet_quarantined / fleet_routed) if fleet_routed else None

    return Metrics(
        resolved_zero_touch=resolved_zero_touch,
        total_resolved=total_resolved,
        zero_touch_rate=zero_touch_rate,
        cost_per_resolved_usd=cost_per_resolved,
        false_positive_rate=false_positive_rate,
        fleet_routed=fleet_routed,
        escalated=escalated,
        quarantined=quarantined,
        total_cost_usd=total_cost,
    )
