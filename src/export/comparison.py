"""Compare two simulation runs and produce a structured diff."""

from pathlib import Path
from typing import Any

from src.export.serialization import load_canonical_result

_VERDICT_RANK = {"Indeterminate": 0, "Fragile": 1, "Moderate": 2, "Resilient": 3}


def compare_runs(run_a_data: dict[str, Any], run_b_data: dict[str, Any]) -> dict[str, Any]:
    """Compare two simulation results and return a structured diff.

    Args:
        run_a_data: Full metrics.json content for run A
        run_b_data: Full metrics.json content for run B

    Returns:
        Structured comparison with verdict diff, metric deltas, vote diffs, etc.
    """
    return {
        "verdict": _compare_verdicts(run_a_data, run_b_data),
        "stability": _compare_stability(run_a_data, run_b_data),
        "adversarial": _compare_adversarial(run_a_data, run_b_data),
        "vote_tally": _compare_votes(run_a_data, run_b_data),
        "dimension_stats": _compare_dimensions(run_a_data, run_b_data),
        "timings": _compare_timings(run_a_data, run_b_data),
        "meta": {
            "run_a_scenario": _scenario_name(run_a_data),
            "run_b_scenario": _scenario_name(run_b_data),
            "run_a_agents": run_a_data.get("agent_count") or _count_agents(run_a_data),
            "run_b_agents": run_b_data.get("agent_count") or _count_agents(run_b_data),
        },
    }


def _scenario_name(data: dict[str, Any]) -> str:
    return data.get("scenario_name") or (data.get("schema") or {}).get("scenario_name") or "Unknown"


def _round_mean_utility(data: dict[str, Any], round_key: str) -> float:
    metrics = data.get("resilience_metrics") or {}
    metric_key = f"mean_utility_{round_key}"
    if metrics.get(metric_key) is not None:
        return float(metrics[metric_key])
    entries = [d for d in ((data.get("rounds") or {}).get(round_key) or []) if not d.get("error")]
    return sum(float(d.get("utility", 0.0)) for d in entries) / len(entries) if entries else 0.0


def _compare_verdicts(a: dict, b: dict) -> dict[str, Any]:
    metrics_a = a.get("resilience_metrics") or {}
    metrics_b = b.get("resilience_metrics") or {}
    verdict_a = metrics_a.get("verdict", "Unknown")
    verdict_b = metrics_b.get("verdict", "Unknown")
    rank_a = _VERDICT_RANK.get(verdict_a)
    rank_b = _VERDICT_RANK.get(verdict_b)
    if rank_a is None or rank_b is None:
        direction = "unknown"
    elif rank_b > rank_a:
        direction = "improved"
    elif rank_b < rank_a:
        direction = "regressed"
    else:
        direction = "unchanged"
    return {
        "run_a": verdict_a,
        "run_b": verdict_b,
        "changed": verdict_a != verdict_b,
        "direction": direction,
    }


def _compare_stability(a: dict, b: dict) -> dict[str, Any]:
    metrics_a = a.get("resilience_metrics") or {}
    metrics_b = b.get("resilience_metrics") or {}
    stability_a = metrics_a.get("decision_stability", 0)
    stability_b = metrics_b.get("decision_stability", 0)
    drift_a = metrics_a.get("utility_drift_mean", 0)
    drift_b = metrics_b.get("utility_drift_mean", 0)
    u_r2_a = _round_mean_utility(a, "r2")
    u_r2_b = _round_mean_utility(b, "r2")
    u_r3_a = _round_mean_utility(a, "r3")
    u_r3_b = _round_mean_utility(b, "r3")
    return {
        "decision_stability": {
            "run_a": stability_a,
            "run_b": stability_b,
            "delta": round(stability_b - stability_a, 4),
        },
        "utility_drift_mean": {
            "run_a": drift_a,
            "run_b": drift_b,
            "delta": round(drift_b - drift_a, 4),
        },
        "mean_utility_r2": {
            "run_a": round(u_r2_a, 4),
            "run_b": round(u_r2_b, 4),
            "delta": round(u_r2_b - u_r2_a, 4),
        },
        "mean_utility_r3": {
            "run_a": round(u_r3_a, 4),
            "run_b": round(u_r3_b, 4),
            "delta": round(u_r3_b - u_r3_a, 4),
        },
    }


def _compare_adversarial(a: dict, b: dict) -> dict[str, Any] | None:
    adv_a = a.get("adversarial_result")
    adv_b = b.get("adversarial_result")
    if not adv_a and not adv_b:
        return None
    adv_a = adv_a or {}
    adv_b = adv_b or {}
    sr_a = float(adv_a.get("survival_rate", 0.0))
    sr_b = float(adv_b.get("survival_rate", 0.0))
    surv_a = int(adv_a.get("surviving_count", 0))
    surv_b = int(adv_b.get("surviving_count", 0))
    def_a = int(adv_a.get("defeated_count", 0))
    def_b = int(adv_b.get("defeated_count", 0))
    return {
        "survival_rate": {"run_a": round(sr_a, 4), "run_b": round(sr_b, 4), "delta": round(sr_b - sr_a, 4)},
        "surviving_count": {"run_a": surv_a, "run_b": surv_b, "delta": surv_b - surv_a},
        "defeated_count": {"run_a": def_a, "run_b": def_b, "delta": def_b - def_a},
        "run_a_key_defeats": list(adv_a.get("key_defeats") or []),
        "run_b_key_defeats": list(adv_b.get("key_defeats") or []),
    }


def _compare_votes(a: dict, b: dict) -> dict[str, Any]:
    """Compare vote tallies across rounds."""
    qm_a = a.get("quantitative_metrics") or {}
    qm_b = b.get("quantitative_metrics") or {}
    tally_a = qm_a.get("vote_tally", {})
    tally_b = qm_b.get("vote_tally", {})

    all_rounds = sorted(set(list(tally_a.keys()) + list(tally_b.keys())))
    comparison = {}
    for round_key in all_rounds:
        ra = tally_a.get(round_key, {})
        rb = tally_b.get(round_key, {})
        all_actions = sorted(set(list(ra.keys()) + list(rb.keys())))
        comparison[round_key] = {
            action: {
                "run_a": ra.get(action, 0),
                "run_b": rb.get(action, 0),
                "delta": rb.get(action, 0) - ra.get(action, 0),
            }
            for action in all_actions
        }
    return comparison


def _compare_dimensions(a: dict, b: dict) -> dict[str, Any]:
    """Compare dimension stats (mean scores per dimension per round)."""
    qm_a = a.get("quantitative_metrics") or {}
    qm_b = b.get("quantitative_metrics") or {}
    dims_a = qm_a.get("dimension_stats", {})
    dims_b = qm_b.get("dimension_stats", {})

    all_rounds = sorted(set(list(dims_a.keys()) + list(dims_b.keys())))
    comparison = {}
    for round_key in all_rounds:
        da = dims_a.get(round_key, {})
        db = dims_b.get(round_key, {})
        all_dims = sorted(set(list(da.keys()) + list(db.keys())))
        comparison[round_key] = {}
        for dim in all_dims:
            mean_a = (da.get(dim) or {}).get("mean", 0)
            mean_b = (db.get(dim) or {}).get("mean", 0)
            comparison[round_key][dim] = {
                "run_a_mean": round(mean_a, 3),
                "run_b_mean": round(mean_b, 3),
                "delta": round(mean_b - mean_a, 3),
            }
    return comparison


def _compare_timings(a: dict, b: dict) -> dict[str, Any]:
    ta = a.get("timings") or {}
    tb = b.get("timings") or {}
    return {
        "run_a_total": ta.get("total", 0),
        "run_b_total": tb.get("total", 0),
        "delta": round((tb.get("total", 0) - ta.get("total", 0)), 2),
    }


def _count_agents(data: dict) -> int:
    """Estimate agent count from available data."""
    if isinstance(data.get("profiles"), list):
        return len(data["profiles"])
    if isinstance(data.get("agents"), list):
        return len(data["agents"])
    qm = data.get("quantitative_metrics") or {}
    tally = qm.get("vote_tally", {})
    if "r1" in tally:
        return sum(tally["r1"].values())
    return 0


def load_run_data(run_dir: str | Path) -> dict[str, Any]:
    """Load canonical result.json (falling back to bundle/simulation.json or metrics.json)."""
    data = load_canonical_result(run_dir)
    if data is None:
        raise FileNotFoundError(f"result.json or metrics.json not found in {run_dir}")
    return data
