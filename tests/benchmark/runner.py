"""CLI runner for the SimulateAI v2 Decision Stress-Test Benchmark Suite.

Usage examples:
    python -m tests.benchmark.runner --dry-run
    python -m tests.benchmark.runner --layer core --with-baseline
    python -m tests.benchmark.runner --pair iter_enterprise_sso --with-baseline
    python -m tests.benchmark.runner --case B01 B02 B06 --runs 3 --judge
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

# Ensure project root is importable when invoked directly
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from config import DEFAULT_MODEL, LLM_PROVIDER, OLLAMA_HOST
from src.engine.pipeline import run_simulation_pipeline
from src.export.serialization import serialize_simulation_result
from src.llm.client import OllamaClient
from src.report.compiler import compute_resilience_metrics
from src.schema.simulation_schema import SimulationSchema
from tests.benchmark.baseline import evaluate_baseline_pairs, run_direct_baseline
from tests.benchmark.checks import (
    _collect_corpus,
    audit_signals_with_judge,
    compute_multi_run_consistency,
    evaluate_pairs,
    evaluate_run_deterministic,
)
from tests.benchmark.models import (
    BenchmarkCase,
    BenchmarkSuiteResult,
    CaseRunEvaluation,
    load_benchmark_cases,
)
from tests.benchmark.report import compute_scorecard, write_benchmark_outputs

DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "results"


async def run_benchmark(
    cases: list[BenchmarkCase],
    *,
    provider: str,
    model: str,
    runs: int = 1,
    mode_override: Optional[str] = None,
    with_baseline: bool = False,
    use_judge: bool = False,
    agents_override: Optional[int] = None,
    save_dir: Optional[Path] = None,
) -> BenchmarkSuiteResult:
    """Execute selected benchmark cases and compute all 8 metrics."""
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = (save_dir or DEFAULT_OUT_DIR) / f"run_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    suite = BenchmarkSuiteResult(
        model=model,
        provider=provider,
        mode=mode_override or "case_default(adversarial)",
        runs_per_case=runs,
        timestamp=datetime.now().isoformat(),
    )
    cases_by_id = {c.id: c for c in cases}

    client = OllamaClient(host=OLLAMA_HOST, model=model, provider=provider)
    try:
        for case in cases:
            mode = mode_override or case.run_config.mode
            stakeholders = (
                [s.to_pipeline_dict() for s in case.custom_stakeholders]
                if case.custom_stakeholders
                else None
            )

            for run_idx in range(runs):
                label = f"[{case.id}] run {run_idx + 1}/{runs} ({mode})"
                print(f"-> {label}: starting...")
                t0 = time.time()
                try:
                    raw_result = await run_simulation_pipeline(
                        client=client,
                        stimulus=case.stimulus,
                        agent_count=(
                            max(len(case.custom_stakeholders), agents_override)
                            if agents_override is not None
                            else case.run_config.agent_count
                        ),
                        concurrency=case.run_config.concurrency,
                        crisis_override=case.run_config.crisis_override,
                        headless=True,
                        rag_enabled=case.run_config.rag_enabled,
                        depth=case.run_config.depth,
                        mode=mode,
                        custom_stakeholders=stakeholders,
                        historical_precedents=case.historical_precedents or None,
                    )
                    elapsed = time.time() - t0
                    ev = evaluate_run_deterministic(
                        case, raw_result, run_index=run_idx, elapsed_s=elapsed
                    )
                    if use_judge:
                        corpus = _collect_corpus(raw_result)
                        ev = await audit_signals_with_judge(
                            client, case, corpus, ev, model=model
                        )
                    suite.case_evals.append(ev)

                    # Persist canonical snapshot per run for offline auditability
                    canonical = serialize_simulation_result(
                        raw_result,
                        run_id=f"{case.id}_r{run_idx}",
                        stimulus=case.stimulus,
                        config={"mode": mode, "model": model, "provider": provider},
                    )
                    snap_path = out_dir / "snapshots" / f"{case.id}_run{run_idx}.json"
                    snap_path.parent.mkdir(parents=True, exist_ok=True)
                    snap_path.write_text(
                        json.dumps(canonical, indent=2, default=str, ensure_ascii=False),
                        encoding="utf-8",
                    )

                    status = "INV!" if ev.catastrophic_inversion else ("OK" if ev.verdict_calibrated else "MISS")
                    print(
                        f"   {label}: verdict={ev.verdict} [{status}] "
                        f"U={ev.mean_utility_r3:+.2f} stab={ev.decision_stability:.2f} "
                        f"({elapsed:.1f}s)"
                    )
                except Exception as exc:
                    elapsed = time.time() - t0
                    traceback.print_exc()
                    suite.case_evals.append(
                        CaseRunEvaluation(
                            case_id=case.id,
                            case_name=case.name,
                            domain=case.domain,
                            layer=case.layer,
                            run_index=run_idx,
                            pair_group=case.pair_group,
                            pair_role=case.pair_role,
                            elapsed_s=elapsed,
                            error=f"{type(exc).__name__}: {exc}",
                        )
                    )
                    print(f"   {label}: FAILED ({elapsed:.1f}s) — {exc}")

            if with_baseline:
                print(f"-> [{case.id}] direct single-call baseline...")
                b_ev = await run_direct_baseline(client, case, model=model)
                suite.baseline_evals.append(b_ev)
                b_status = "ERR" if b_ev.error else ("OK" if b_ev.verdict_calibrated else "MISS")
                print(
                    f"   [{case.id}] baseline: verdict={b_ev.verdict} [{b_status}] "
                    f"U={b_ev.estimated_utility:+.2f} ({b_ev.elapsed_s:.1f}s)"
                )
    finally:
        await client.aclose()

    suite.pair_evals = evaluate_pairs(suite.case_evals, cases_by_id=cases_by_id)
    suite.consistency = compute_multi_run_consistency(suite.case_evals)
    if suite.baseline_evals:
        suite.baseline_pair_evals = evaluate_baseline_pairs(suite.baseline_evals, cases_by_id)

    md_path, json_path = write_benchmark_outputs(suite, out_dir)
    sc = compute_scorecard(suite)
    print("\n=== BENCHMARK SCORECARD ===")
    print(json.dumps(sc, indent=2))
    print(f"\nReport written to: {md_path}")
    print(f"JSON written to:   {json_path}")
    return suite


def replay_snapshots(replay_dir: Path, cases: list[BenchmarkCase]) -> BenchmarkSuiteResult:
    """Re-score saved canonical snapshots with zero LLM calls."""
    snap_dir = replay_dir / "snapshots" if (replay_dir / "snapshots").is_dir() else replay_dir
    suite = BenchmarkSuiteResult(
        model="replay",
        provider="local",
        mode="replay",
        runs_per_case=1,
        timestamp=datetime.now().isoformat(),
    )
    cases_by_id = {c.id: c for c in cases}
    for case in cases:
        for run_idx, snap_path in enumerate(sorted(snap_dir.glob(f"{case.id}_run*.json"))):
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
            rounds = snap.get("rounds") or {}
            schema = SimulationSchema.from_dict(snap["schema"])
            snap["resilience_metrics"] = compute_resilience_metrics(
                rounds.get("r2") or [], rounds.get("r3") or [], schema,
            )
            ev = evaluate_run_deterministic(case, snap, run_index=run_idx)
            suite.case_evals.append(ev)
            status = "OK" if ev.verdict_calibrated else ("INV!" if ev.catastrophic_inversion else "MISS")
            print(f"   [{case.id}] replay {snap_path.name}: verdict={ev.verdict} [{status}] U={ev.mean_utility_r3:+.2f}")
    suite.pair_evals = evaluate_pairs(suite.case_evals, cases_by_id=cases_by_id)
    suite.consistency = compute_multi_run_consistency(suite.case_evals)
    print("\n=== REPLAY SCORECARD (0 TOKENS) ===")
    print(json.dumps(compute_scorecard(suite), indent=2))
    return suite


def _print_dry_run(cases: list[BenchmarkCase]) -> None:
    print(f"Validated {len(cases)} benchmark case(s):\n")
    for c in cases:
        pair_info = f" [{c.pair_group}:{c.pair_role}]" if c.pair_group else ""
        stakeholders = f" +{len(c.custom_stakeholders)} custom" if c.custom_stakeholders else ""
        print(
            f"  - {c.id:<36} | {c.domain:<17} | {c.layer:<9} | "
            f"expected={','.join(c.expected.verdicts_allowed):<18} | "
            f"signals={len(c.expected.must_catch_signals)} nums={len(c.expected.required_numeric_citations)}"
            f"{stakeholders}{pair_info}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="SimulateAI v2 Decision Stress-Test Benchmark")
    parser.add_argument("--case", nargs="+", default=None, help="Filter by case ID or prefix (e.g. B01 B05)")
    parser.add_argument("--layer", choices=["core", "iteration", "edge_case"], default=None)
    parser.add_argument("--domain", choices=["product_strategy", "engineering_rfc", "policy_regulatory", "operations"], default=None)
    parser.add_argument("--pair", default=None, help="Filter by pair_group (e.g. iter_enterprise_sso)")
    parser.add_argument("--runs", type=int, default=1, help="Number of runs per case (use 3 for consistency)")
    parser.add_argument("--mode", choices=["adversarial", "collaborative"], default=None, help="Override mode")
    parser.add_argument("--provider", default=LLM_PROVIDER, help=f"LLM provider (default: {LLM_PROVIDER})")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"LLM model (default: {DEFAULT_MODEL})")
    parser.add_argument("--with-baseline", action="store_true", help="Also run Direct Single-Call LLM baseline")
    parser.add_argument("--judge", action="store_true", help="Run Tier B verbatim-quote LLM checklist audit")
    parser.add_argument("--dry-run", action="store_true", help="Validate YAML cases and exit without LLM calls")
    parser.add_argument("--agents", type=int, default=None, help="Override agent count per case (saves tokens)")
    parser.add_argument("--replay", type=Path, default=None, help="Re-score saved snapshots directory with 0 tokens")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory for reports and snapshots")
    args = parser.parse_args()

    cases = load_benchmark_cases(
        case_ids=args.case,
        layer=args.layer,
        domain=args.domain,
        pair_group=args.pair,
    )
    if not cases:
        print("No benchmark cases matched the given filters.")
        sys.exit(1)

    if args.dry_run:
        _print_dry_run(cases)
        return

    if args.replay is not None:
        replay_snapshots(args.replay, cases)
        return

    asyncio.run(
        run_benchmark(
            cases,
            provider=args.provider,
            model=args.model,
            runs=max(1, args.runs),
            mode_override=args.mode,
            with_baseline=args.with_baseline,
            use_judge=args.judge,
            agents_override=args.agents,
            save_dir=args.save_dir,
        )
    )


if __name__ == "__main__":
    main()
