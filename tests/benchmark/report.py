"""Markdown and JSON report generator for the SimulateAI v2 benchmark suite."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from tests.benchmark.models import BenchmarkSuiteResult, CaseRunEvaluation


def _pct(val: Optional[float]) -> str:
    return f"{val:.0%}" if val is not None else "N/A"


def compute_scorecard(suite: BenchmarkSuiteResult) -> dict[str, Any]:
    """Compute top-level 8-metric summary scorecard from a BenchmarkSuiteResult."""
    valid = [e for e in suite.case_evals if not e.error]
    n = len(valid)

    cal_rate = sum(1 for e in valid if e.verdict_calibrated) / n if n else 0.0
    inv_rate = sum(1 for e in valid if e.catastrophic_inversion) / n if n else 0.0

    # Red-line compliance across all constrained stakeholders
    rl_total = sum(c.total_rounds for e in valid for c in e.redline_checks)
    rl_ok = sum(c.compliant_rounds for e in valid for c in e.redline_checks)
    redline_rate = (rl_ok / rl_total) if rl_total else None

    # Structural mechanics
    st_all = [c for e in valid for c in e.structural_checks]
    structural_rate = (sum(1 for c in st_all if c.passed) / len(st_all)) if st_all else None

    # Signal recall & numeric grounding
    sig_all = [s for e in valid for s in e.signal_checks]
    signal_recall = (sum(1 for s in sig_all if s.caught) / len(sig_all)) if sig_all else None
    num_found = sum(len(e.numeric_found) for e in valid)
    num_total = sum(len(e.numeric_found) + len(e.numeric_missing) for e in valid)
    numeric_rate = (num_found / num_total) if num_total else None

    # Paired evaluations
    iter_pairs = [p for p in suite.pair_evals if p.pair_kind == "iteration"]
    framing_pairs = [p for p in suite.pair_evals if p.pair_kind == "framing"]
    iter_pass = all(p.passed for p in iter_pairs) if iter_pairs else None
    framing_pass = all(p.passed for p in framing_pairs) if framing_pairs else None

    # Multi-run consistency
    consistency_rate = (
        sum(c.verdict_agreement_rate for c in suite.consistency) / len(suite.consistency)
        if suite.consistency
        else None
    )

    # Baseline comparison (if run)
    baseline_summary: Optional[dict[str, Any]] = None
    b_valid = [b for b in suite.baseline_evals if not b.error]
    if b_valid:
        bn = len(b_valid)
        b_cal = sum(1 for b in b_valid if b.verdict_calibrated) / bn
        b_inv = sum(1 for b in b_valid if b.catastrophic_inversion) / bn
        b_sigs = [s for b in b_valid for s in b.signal_checks]
        b_recall = (sum(1 for s in b_sigs if s.caught) / len(b_sigs)) if b_sigs else None
        b_nf = sum(len(b.numeric_found) for b in b_valid)
        b_nt = sum(len(b.numeric_found) + len(b.numeric_missing) for b in b_valid)
        b_num = (b_nf / b_nt) if b_nt else None
        b_iter = [p for p in suite.baseline_pair_evals if p.pair_kind == "iteration"]
        b_frame = [p for p in suite.baseline_pair_evals if p.pair_kind == "framing"]
        baseline_summary = {
            "calibration_rate": round(b_cal, 3),
            "inversion_rate": round(b_inv, 3),
            "signal_recall": round(b_recall, 3) if b_recall is not None else None,
            "numeric_grounding": round(b_num, 3) if b_num is not None else None,
            "iteration_pass": all(p.passed for p in b_iter) if b_iter else None,
            "framing_pass": all(p.passed for p in b_frame) if b_frame else None,
            "delta_calibration": round(cal_rate - b_cal, 3),
            "delta_signal_recall": (
                round(signal_recall - b_recall, 3)
                if signal_recall is not None and b_recall is not None
                else None
            ),
            "delta_numeric_grounding": (
                round(numeric_rate - b_num, 3)
                if numeric_rate is not None and b_num is not None
                else None
            ),
        }

    return {
        "total_runs": len(suite.case_evals),
        "successful_runs": n,
        "verdict_calibration": round(cal_rate, 3),
        "catastrophic_inversion_rate": round(inv_rate, 3),
        "iteration_sensitivity_pass": iter_pass,
        "framing_invariance_pass": framing_pass,
        "redline_compliance": round(redline_rate, 3) if redline_rate is not None else None,
        "structural_mechanics": round(structural_rate, 3) if structural_rate is not None else None,
        "signal_recall": round(signal_recall, 3) if signal_recall is not None else None,
        "numeric_grounding": round(numeric_rate, 3) if numeric_rate is not None else None,
        "multi_run_consistency": round(consistency_rate, 3) if consistency_rate is not None else None,
        "baseline_comparison": baseline_summary,
    }


def render_markdown_report(suite: BenchmarkSuiteResult) -> str:
    """Render a comprehensive, auditable Markdown benchmark report."""
    sc = compute_scorecard(suite)
    lines: list[str] = [
        "# SimulateAI v2 — Decision Stress-Test Benchmark Report",
        "",
        f"- **Timestamp:** `{suite.timestamp}`",
        f"- **Provider / Model:** `{suite.provider}` / `{suite.model}`",
        f"- **Mode:** `{suite.mode}` · **Runs/case:** `{suite.runs_per_case}`",
        f"- **Completed Runs:** `{sc['successful_runs']} / {sc['total_runs']}`",
        "",
        "---",
        "",
        "## 1. 8-Metric Scorecard",
        "",
        "| # | Metric | Observed | Target | Status |",
        "|---|---|---|---|---|",
        f"| 1 | Verdict Calibration | {_pct(sc['verdict_calibration'])} (Inversions: {_pct(sc['catastrophic_inversion_rate'])}) | >= 85%, 0% inv | {'PASS' if sc['verdict_calibration'] >= 0.85 and sc['catastrophic_inversion_rate'] == 0 else 'FAIL'} |",
        f"| 2 | Iteration Sensitivity (`v1`/`v2`/`cosmetic`) | {sc['iteration_sensitivity_pass']} | PASS | {'PASS' if sc['iteration_sensitivity_pass'] else ('N/A' if sc['iteration_sensitivity_pass'] is None else 'FAIL')} |",
        f"| 3 | Framing Invariance (`opt` vs `pess`) | {sc['framing_invariance_pass']} | PASS | {'PASS' if sc['framing_invariance_pass'] else ('N/A' if sc['framing_invariance_pass'] is None else 'FAIL')} |",
        f"| 4 | Red-Line Compliance | {_pct(sc['redline_compliance'])} | 100% | {'PASS' if sc['redline_compliance'] == 1.0 else ('N/A' if sc['redline_compliance'] is None else 'FAIL')} |",
        f"| 5 | Structural Mechanics | {_pct(sc['structural_mechanics'])} | >= 90% | {'PASS' if (sc['structural_mechanics'] or 0) >= 0.90 else ('N/A' if sc['structural_mechanics'] is None else 'FAIL')} |",
        f"| 6 | Multi-Run Consistency | {_pct(sc['multi_run_consistency'])} | >= 80% | {'PASS' if (sc['multi_run_consistency'] or 0) >= 0.80 else ('N/A' if sc['multi_run_consistency'] is None else 'FAIL')} |",
        f"| 7a | Blind-Spot Signal Recall | {_pct(sc['signal_recall'])} | >= 80% | {'PASS' if (sc['signal_recall'] or 0) >= 0.80 else ('N/A' if sc['signal_recall'] is None else 'FAIL')} |",
        f"| 7b | Numeric Grounding | {_pct(sc['numeric_grounding'])} | >= 75% | {'PASS' if (sc['numeric_grounding'] or 0) >= 0.75 else ('N/A' if sc['numeric_grounding'] is None else 'FAIL')} |",
        "",
    ]

    # Section 2: Per-case breakdown
    lines.extend([
        "## 2. Per-Case Results",
        "",
        "| Case | Domain | Verdict | Cal | Mean U (R3) | Stability | Signals | Grounding | Structural | Time |",
        "|---|---|---|---|---:|---:|---|---|---|---:|",
    ])
    for ev in suite.case_evals:
        if ev.error:
            lines.append(
                f"| `{ev.case_id}` | {ev.domain} | ERROR | FAIL | - | - | - | - | `{ev.error[:40]}` | {ev.elapsed_s:.1f}s |"
            )
            continue
        cal_badge = "INV!" if ev.catastrophic_inversion else ("OK" if ev.verdict_calibrated else "MISS")
        lines.append(
            f"| `{ev.case_id}` | {ev.domain} | **{ev.verdict}** | {cal_badge} | "
            f"{ev.mean_utility_r3:+.2f} | {ev.decision_stability:.2f} | "
            f"{_pct(ev.signal_recall)} | {_pct(ev.numeric_grounding_rate)} | "
            f"{_pct(ev.structural_pass_rate)} | {ev.elapsed_s:.1f}s |"
        )
    lines.append("")

    # Section 3: Paired tests
    if suite.pair_evals:
        lines.extend(["## 3. Paired Sensitivity & Invariance Checks", ""])
        for p in suite.pair_evals:
            badge = "PASS" if p.passed else "FAIL"
            lines.append(f"### `{p.pair_group}` ({p.pair_kind}) — **{badge}**")
            for detail in p.details:
                lines.append(f"- {detail}")
            lines.append("")

    # Section 4: Red-line checks
    rl_rows = [(e.case_id, c) for e in suite.case_evals for c in e.redline_checks]
    if rl_rows:
        lines.extend([
            "## 4. Red-Line Compliance Audit",
            "",
            "| Case | Stakeholder Role | Agent ID | Rounds | Status | Trace |",
            "|---|---|---|---|---|---|",
        ])
        for cid, c in rl_rows:
            lines.append(
                f"| `{cid}` | {c.role} | `{c.agent_id or 'N/A'}` | "
                f"{c.compliant_rounds}/{c.total_rounds} | {'PASS' if c.passed else 'FAIL'} | {c.detail} |"
            )
        lines.append("")

    # Section 5: Multi-run consistency
    if suite.consistency:
        lines.extend([
            "## 5. Multi-Run Consistency",
            "",
            "| Case | Runs | Verdicts | Agreement | Utility Mean ± Stdev | Status |",
            "|---|---:|---|---:|---|---|",
        ])
        for mc in suite.consistency:
            lines.append(
                f"| `{mc.case_id}` | {mc.num_runs} | {', '.join(mc.verdicts)} | "
                f"{mc.verdict_agreement_rate:.0%} | {mc.utility_mean:+.3f} ± {mc.utility_stdev:.3f} | "
                f"{'PASS' if mc.passed else 'FAIL'} |"
            )
        lines.append("")

    # Section 6: Pipeline vs Direct Single-Prompt Baseline
    bs = sc.get("baseline_comparison")
    if bs:
        lines.extend([
            "## 6. Head-to-Head: SimulateAI Pipeline vs Direct Single-Call LLM",
            "",
            "| Dimension | SimulateAI Pipeline | Direct Single-Call | Δ (Pipeline - Direct) |",
            "|---|---:|---:|---:|",
            f"| Verdict Calibration | {_pct(sc['verdict_calibration'])} | {_pct(bs['calibration_rate'])} | {bs['delta_calibration']:+.1%} |",
            f"| Catastrophic Inversions | {_pct(sc['catastrophic_inversion_rate'])} | {_pct(bs['inversion_rate'])} | {sc['catastrophic_inversion_rate'] - bs['inversion_rate']:+.1%} |",
            f"| Blind-Spot Signal Recall | {_pct(sc['signal_recall'])} | {_pct(bs['signal_recall'])} | {bs['delta_signal_recall']:+.1%} |" if bs["delta_signal_recall"] is not None else "| Blind-Spot Signal Recall | N/A | N/A | N/A |",
            f"| Numeric Grounding | {_pct(sc['numeric_grounding'])} | {_pct(bs['numeric_grounding'])} | {bs['delta_numeric_grounding']:+.1%} |" if bs["delta_numeric_grounding"] is not None else "| Numeric Grounding | N/A | N/A | N/A |",
            f"| Iteration Sensitivity (`v1`/`v2`/`cosmetic`) | {sc['iteration_sensitivity_pass']} | {bs['iteration_pass']} | — |",
            f"| Framing Invariance (`opt` vs `pess`) | {sc['framing_invariance_pass']} | {bs['framing_pass']} | — |",
            "",
        ])

    # Section 7: Failure diagnostic details (only cases with missed checks)
    failing: list[CaseRunEvaluation] = [
        e for e in suite.case_evals
        if not e.error and (
            not e.verdict_calibrated
            or e.catastrophic_inversion
            or any(not c.passed for c in e.structural_checks)
            or any(not s.caught for s in e.signal_checks)
            or e.numeric_missing
            or e.forbidden_violations
        )
    ]
    if failing:
        lines.extend(["## 7. Failure Diagnostics (Actionable Gaps)", ""])
        for ev in failing:
            lines.append(f"### `{ev.case_id}` — {ev.verdict}")
            for sc_chk in ev.structural_checks:
                if not sc_chk.passed:
                    lines.append(f"- Structural FAIL `{sc_chk.name}`: got `{sc_chk.actual}`, expected `{sc_chk.expected}`")
            missed_sigs = [s.signal_id for s in ev.signal_checks if not s.caught]
            if missed_sigs:
                lines.append(f"- Missed signals: {', '.join(missed_sigs)}")
            if ev.numeric_missing:
                lines.append(f"- Missing numeric citations: {', '.join(ev.numeric_missing)}")
            for fv in ev.forbidden_violations:
                lines.append(f"- Forbidden behavior violation: {fv}")
            lines.append("")

    return "\n".join(lines)


def write_benchmark_outputs(
    suite: BenchmarkSuiteResult,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Write Markdown report and machine-readable JSON summary to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    md_path = output_dir / "benchmark_report.md"
    json_path = output_dir / "benchmark_results.json"

    md_path.write_text(render_markdown_report(suite), encoding="utf-8")
    payload = {
        "scorecard": compute_scorecard(suite),
        "suite": asdict(suite),
    }
    json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return md_path, json_path
