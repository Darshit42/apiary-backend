"""Backend-computed operational monitoring: fleet uptime/health, cycle freshness,
and the run-health pass/fail readings — derived from the engine's raw timeline
(/v1/events), fleet snapshot (/v1/fleet), cycles (/v1/health) and rate (/v1/rate).
"""
from __future__ import annotations

from app.config import settings
from app.schemas import AgentHealth, CycleStatus, FleetHealth, RateHealth, RunHealth
from app.timeutil import age_seconds

_STALL_KINDS = {"nudged", "blocked_permission", "stuck"}
_TERMINAL_KINDS = {"reclaimed", "quarantined", "pr_opened", "kicked"}


def _latest_ts(events: list[dict], agent_id: str, kinds: set[str] | None = None) -> str | None:
    # events arrive newest-first from the engine
    for e in events:
        if e.get("agent_id") == agent_id and (kinds is None or e.get("kind") in kinds):
            return e.get("ts")
    return None


def fleet_health(fleet: list[dict], events: list[dict], cycles: dict) -> FleetHealth:
    counts = {"working": 0, "stuck": 0, "dead": 0, "idle": 0, "active": 0}
    agents: list[AgentHealth] = []
    for a in fleet:
        st = a.get("state", "")
        counts[st] = counts.get(st, 0) + 1
        if st in ("working", "stuck"):
            counts["active"] += 1
        spawn_ts = _latest_ts(events, a["agent_id"], {"agent_spawned", "claimed"})
        state_ts = _latest_ts(events, a["agent_id"])
        agents.append(AgentHealth(
            agent_id=a["agent_id"], state=st, current_issue=a.get("current_issue"),
            tokens_since_last_pr=a.get("tokens_since_last_pr", 0), nudges=a.get("nudges", 0),
            last_heartbeat=a.get("last_heartbeat"),
            heartbeat_age_seconds=age_seconds(a.get("last_heartbeat")),
            uptime_seconds=age_seconds(spawn_ts),
            state_age_seconds=age_seconds(state_ts),
        ))

    cyc: list[CycleStatus] = []
    timers_firing = False
    for comp, last in (cycles or {}).items():
        age = age_seconds(last)
        stale = age is None or age > settings.cycle_stale_seconds
        cyc.append(CycleStatus(component=comp, last_run_at=last, age_seconds=age, stale=stale))
        if comp == "supervisor" and not stale:
            timers_firing = True
    cyc.sort(key=lambda c: c.component)
    return FleetHealth(agents=agents, counts=counts, cycles=cyc, timers_firing=timers_firing)


def rate_health(samples: list[dict]) -> RateHealth:
    if not samples:
        return RateHealth(samples=0, healthy=True)   # no data yet -> not a failure
    latest = samples[0]
    rem = latest.get("remaining")
    lim = latest.get("limit")
    rems = [s["remaining"] for s in samples if s.get("remaining") is not None]
    healthy = True
    if rem is not None and lim:
        healthy = rem > settings.rate_healthy_fraction * lim
    return RateHealth(remaining=rem, limit=lim,
                      min_remaining=min(rems) if rems else None,
                      samples=len(samples), healthy=healthy)


def run_health(events: list[dict], samples: list[dict], timers_firing: bool) -> RunHealth:
    fail_to_start = sum(1 for e in events if e.get("kind") == "fail_to_start")

    # unresolved stalls: an issue with a stall event and no NEWER terminal event.
    by_issue: dict[int, list[dict]] = {}
    for e in events:  # newest-first
        n = e.get("issue_number")
        if isinstance(n, int):
            by_issue.setdefault(n, []).append(e)
    unresolved = 0
    for evs in by_issue.values():
        stall_i = next((i for i, e in enumerate(evs) if e["kind"] in _STALL_KINDS), None)
        if stall_i is None:
            continue
        term_i = next((i for i, e in enumerate(evs) if e["kind"] in _TERMINAL_KINDS), None)
        if term_i is None or term_i > stall_i:   # smaller index == newer
            unresolved += 1

    rate = rate_health(samples)
    ok = fail_to_start == 0 and unresolved == 0 and rate.healthy and timers_firing
    return RunHealth(fail_to_start=fail_to_start, unresolved_stalls=unresolved,
                     rate=rate, timers_firing=timers_firing, ok=ok)
