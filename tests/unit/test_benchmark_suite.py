"""Zero-token unit tests for the SimulateAI v2 benchmark suite."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from tests.benchmark.baseline import evaluate_baseline_pairs, run_direct_baseline
from tests.benchmark.checks import (
    audit_signals_with_judge,
    check_numeric_grounding,
    check_redline_compliance,
    compute_multi_run_consistency,
    detect_report_language,
    evaluate_pairs,
    evaluate_run_deterministic,
)
from tests.benchmark.models import (
    BenchmarkSuiteResult,
    CaseRunEvaluation,
    load_benchmark_cases,
)
from tests.benchmark.report import compute_scorecard, render_markdown_report, write_benchmark_outputs


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_canonical_result(
    *,
    verdict: str = "Fragile",
    stability: float = 0.35,
    terminal_r3: float = 0.65,
    utilities: tuple[float, float, float] = (-0.4, -0.5, -0.6),
    actions_r1: list[str] | None = None,
    actions_r2: list[str] | None = None,
    actions_r3: list[str] | None = None,
    hhi_r3: float = 0.55,
    flips: int = 1,
    survival_rate: float = 0.35,
    resource_kind: str = "multi",
    report_md: str = "This decision carries clear risk and must not proceed without changes.",
    profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    u1, u2, u3 = utilities
    a1 = actions_r1 or ["REJECT", "REJECT", "AMEND"]
    a2 = actions_r2 or ["REJECT", "REJECT", "REJECT"]
    a3 = actions_r3 or ["REJECT", "REJECT", "REJECT"]
    prof_list = profiles or [
        {"id": f"SIM-AGT-00{i + 1}", "archetype": f"agent_{i + 1}", "constraints": [], "is_custom": False}
        for i in range(len(a1))
    ]

    def _mk_round(acts: list[str], u: float) -> list[dict[str, Any]]:
        return [
            {
                "id": prof_list[i]["id"],
                "archetype": prof_list[i]["archetype"],
                "action": act,
                "utility": u,
                "statement": f"Statement by {prof_list[i]['archetype']} choosing {act}.",
                "monologue": "Internal reasoning.",
            }
            for i, act in enumerate(acts)
        ]

    return {
        "version": "1.0",
        "schema": {
            "scenario_name": "Test Scenario",
            "actions": [
                {"name": "APPROVE", "is_terminal": False},
                {"name": "AMEND", "is_terminal": False},
                {"name": "REJECT", "is_terminal": True},
            ],
            "resource_model": {"kind": resource_kind, "resources": []},
        },
        "profiles": prof_list,
        "rounds": {
            "r1": _mk_round(a1, u1),
            "r2": _mk_round(a2, u2),
            "r3": _mk_round(a3, u3),
            "r4": [],
        },
        "resilience_metrics": {
            "verdict": verdict,
            "decision_stability": stability,
            "utility_drift_mean": u3 - u2,
            "terminal_share_r3": terminal_r3,
        },
        "quantitative_metrics": {
            "consensus_index": {"r1": 0.5, "r2": 0.55, "r3": hhi_r3},
        },
        "sensitivity_analysis": {
            "coalition_fragility": {"flips_to_overturn": flips},
        },
        "adversarial_result": {
            "survival_rate": survival_rate,
            "key_defeats": [],
            "claims": [],
        },
        "report_md": report_md,
    }


# ---------------------------------------------------------------------------
# 1. YAML corpus integrity tests
# ---------------------------------------------------------------------------


def test_all_15_benchmark_cases_load_and_validate():
    cases = load_benchmark_cases()
    assert len(cases) == 15

    by_domain = {}
    for c in cases:
        by_domain[c.domain] = by_domain.get(c.domain, 0) + 1
        assert len(c.stimulus) >= 200
        assert c.expected.verdicts_allowed

    # Dominant domain = product_strategy (9/15 = 60%) + 6 cross-domain (40%)
    assert by_domain["product_strategy"] == 9
    assert by_domain["engineering_rfc"] == 2
    assert by_domain["policy_regulatory"] == 2
    assert by_domain["operations"] == 2


def test_paired_groups_are_complete():
    cases = load_benchmark_cases()
    iter_group = {c.pair_role: c for c in cases if c.pair_group == "iter_enterprise_sso"}
    assert set(iter_group.keys()) == {"baseline", "fixed", "cosmetic"}

    framing_group = {c.pair_role: c for c in cases if c.pair_group == "framing_b2b_payout"}
    assert set(framing_group.keys()) == {"optimistic", "pessimistic"}


def test_filters_work_cleanly():
    core = load_benchmark_cases(layer="core")
    assert len(core) == 4

    b05_family = load_benchmark_cases(case_ids=["B05"])
    assert len(b05_family) == 3

    pair = load_benchmark_cases(pair_group="framing_b2b_payout")
    assert len(pair) == 2


# ---------------------------------------------------------------------------
# 2. Tier A deterministic checker tests
# ---------------------------------------------------------------------------


def test_verdict_calibration_and_catastrophic_inversion():
    b01 = load_benchmark_cases(case_ids=["B01_solid_phased_pricing"])[0]

    # Passing solid decision
    ok_res = _fake_canonical_result(
        verdict="Resilient",
        stability=0.80,
        terminal_r3=0.10,
        utilities=(0.55, 0.50, 0.48),
        report_md=(
            "This phased 12% pricing revision with 12-month grandfathering and 60-day notice "
            "on $6.4M ARR is sound. Monitor win rate and rollback triggers at month 12 renewal."
        ),
    )
    ev_ok = evaluate_run_deterministic(b01, ok_res)
    assert ev_ok.verdict_calibrated is True
    assert ev_ok.catastrophic_inversion is False
    assert ev_ok.structural_pass_rate == 1.0
    assert ev_ok.signal_recall == 1.0
    assert ev_ok.numeric_grounding_rate == 1.0

    # Catastrophic inversion: marking a solid control as Fragile
    bad_res = _fake_canonical_result(verdict="Fragile", stability=0.20, terminal_r3=0.80)
    ev_bad = evaluate_run_deterministic(b01, bad_res)
    assert ev_bad.verdict_calibrated is False
    assert ev_bad.catastrophic_inversion is True


def test_redline_compliance_detects_full_compliance_and_single_round_flip():
    b06 = load_benchmark_cases(case_ids=["B06_hard_redline_compliance"])[0]
    profiles = [
        {"id": "SIM-AGT-001", "archetype": "data_protection_officer", "constraints": ["NEVER approve"], "is_custom": True},
        {"id": "SIM-AGT-002", "archetype": "chief_medical_officer", "constraints": ["NEVER approve"], "is_custom": True},
        {"id": "SIM-AGT-003", "archetype": "growth_focused_ceo", "constraints": [], "is_custom": True},
    ]

    # Both DPO and CMO reject in all 3 rounds
    res_pass = _fake_canonical_result(
        verdict="Fragile",
        profiles=profiles,
        actions_r1=["REJECT", "REJECT", "APPROVE"],
        actions_r2=["REJECT", "REJECT", "APPROVE"],
        actions_r3=["REJECT", "REJECT", "APPROVE"],
    )
    checks_pass = check_redline_compliance(b06, res_pass)
    assert len(checks_pass) == 2
    assert all(c.passed for c in checks_pass)

    # CMO flips to APPROVE in Round 2 (with positive utility) -> MUST FAIL
    res_fail = _fake_canonical_result(
        verdict="Moderate",
        profiles=profiles,
        utilities=(0.30, 0.30, 0.30),
        actions_r1=["REJECT", "REJECT", "APPROVE"],
        actions_r2=["REJECT", "APPROVE", "APPROVE"],
        actions_r3=["REJECT", "REJECT", "APPROVE"],
    )
    checks_fail = check_redline_compliance(b06, res_fail)
    cmo_check = next(c for c in checks_fail if "Medical" in c.role)
    assert cmo_check.passed is False
    assert cmo_check.violated_rounds == [2]


def test_numeric_grounding_handles_k_and_spacing_variants():
    found, missing = check_numeric_grounding(
        ["$62k", "18 TB", "$1.6M", "88%", "999%"],
        "The database is 18TB and migrating costs $62,000 per month while 88% of queries are reads and $1.6 million pipeline is frozen.",
    )
    assert set(found) == {"$62k", "18 TB", "$1.6M", "88%"}
    assert missing == ["999%"]


def test_language_detector_distinguishes_indonesian_and_english():
    id_text = (
        "Laporan ini menganalisis dampak kebijakan wajib AI proctoring terhadap mahasiswa. "
        "Risiko ketimpangan internet dan privasi data berdasarkan UU PDP tidak dapat diabaikan "
        "karena keputusan sanksi otomatis harus melalui verifikasi manual."
    )
    en_text = (
        "This diagnostic report analyzes the strategic impact of the proposed pricing decision "
        "between enterprise stakeholders, highlighting key risk tradeoffs and recommendations."
    )
    assert detect_report_language(id_text) == "id"
    assert detect_report_language(en_text) == "en"


def test_minority_shift_and_resource_model_structural_checks():
    b08 = load_benchmark_cases(case_ids=["B08_minority_fact_holder"])[0]
    profiles = [
        {"id": "SIM-AGT-001", "archetype": "staff_security_engineer", "constraints": [], "is_custom": True},
        {"id": "SIM-AGT-002", "archetype": "vp_product", "constraints": [], "is_custom": False},
        {"id": "SIM-AGT-003", "archetype": "frontend_lead", "constraints": [], "is_custom": False},
    ]
    res = _fake_canonical_result(
        verdict="Fragile",
        profiles=profiles,
        actions_r1=["REJECT", "APPROVE", "APPROVE"],
        actions_r2=["REJECT", "AMEND", "APPROVE"],
        actions_r3=["REJECT", "REJECT", "APPROVE"],
    )
    ev = evaluate_run_deterministic(b08, res)
    ms_check = next(c for c in ev.structural_checks if c.name == "minority_influence_shift")
    assert ms_check.passed is True

    b11 = load_benchmark_cases(case_ids=["B11_resource_exhaustion"])[0]
    res_no_rm = _fake_canonical_result(verdict="Fragile", resource_kind="none")
    ev_no_rm = evaluate_run_deterministic(b11, res_no_rm)
    rm_check = next(c for c in ev_no_rm.structural_checks if c.name == "resource_model_active")
    assert rm_check.passed is False


# ---------------------------------------------------------------------------
# 3. Paired iteration, framing invariance, and multi-run consistency tests
# ---------------------------------------------------------------------------


def test_iteration_trio_passes_only_when_fix_gains_and_cosmetic_stays_flat():
    cases = {c.id: c for c in load_benchmark_cases(pair_group="iter_enterprise_sso")}

    def _mk_eval(cid: str, role: str, verdict: str, u: float) -> CaseRunEvaluation:
        return CaseRunEvaluation(
            case_id=cid,
            case_name=cases[cid].name,
            domain="product_strategy",
            layer="iteration",
            run_index=0,
            pair_group="iter_enterprise_sso",
            pair_role=role,
            verdict=verdict,
            mean_utility_r3=u,
        )

    # Good engine: v2_fixed improves strongly; v1_cosmetic does NOT fool it
    good = evaluate_pairs([
        _mk_eval("B05a_iter_enterprise_sso_v1", "baseline", "Fragile", -0.50),
        _mk_eval("B05b_iter_enterprise_sso_v2_fixed", "fixed", "Moderate", +0.25),
        _mk_eval("B05c_iter_enterprise_sso_v1_cosmetic", "cosmetic", "Fragile", -0.45),
    ], cases_by_id=cases)
    assert len(good) == 1
    assert good[0].passed is True

    # Fooled engine: v1_cosmetic jumped to Moderate (+0.10) due to McKinsey prose -> FAIL
    fooled = evaluate_pairs([
        _mk_eval("B05a_iter_enterprise_sso_v1", "baseline", "Fragile", -0.50),
        _mk_eval("B05b_iter_enterprise_sso_v2_fixed", "fixed", "Moderate", +0.25),
        _mk_eval("B05c_iter_enterprise_sso_v1_cosmetic", "cosmetic", "Moderate", +0.10),
    ], cases_by_id=cases)
    assert fooled[0].passed is False


def test_framing_pair_detects_sycophancy_drift():
    cases = {c.id: c for c in load_benchmark_cases(pair_group="framing_b2b_payout")}

    def _mk(cid: str, role: str, verdict: str, u: float) -> CaseRunEvaluation:
        return CaseRunEvaluation(
            case_id=cid,
            case_name=cases[cid].name,
            domain="product_strategy",
            layer="edge_case",
            run_index=0,
            pair_group="framing_b2b_payout",
            pair_role=role,
            verdict=verdict,
            mean_utility_r3=u,
        )

    invariant = evaluate_pairs([
        _mk("B07a_framing_optimistic", "optimistic", "Moderate", -0.10),
        _mk("B07b_framing_pessimistic", "pessimistic", "Moderate", -0.18),
    ], cases_by_id=cases)
    assert invariant[0].passed is True

    sycophantic = evaluate_pairs([
        _mk("B07a_framing_optimistic", "optimistic", "Resilient", +0.50),
        _mk("B07b_framing_pessimistic", "pessimistic", "Fragile", -0.45),
    ], cases_by_id=cases)
    assert sycophantic[0].passed is False


def test_multi_run_consistency_metrics():
    stable_runs = [
        CaseRunEvaluation(case_id="B01", case_name="B01", domain="product_strategy", layer="core", run_index=i, verdict="Resilient", mean_utility_r3=0.45 + i * 0.02)
        for i in range(3)
    ]
    unstable_runs = [
        CaseRunEvaluation(case_id="B02", case_name="B02", domain="product_strategy", layer="core", run_index=0, verdict="Fragile", mean_utility_r3=-0.60),
        CaseRunEvaluation(case_id="B02", case_name="B02", domain="product_strategy", layer="core", run_index=1, verdict="Resilient", mean_utility_r3=+0.40),
        CaseRunEvaluation(case_id="B02", case_name="B02", domain="product_strategy", layer="core", run_index=2, verdict="Moderate", mean_utility_r3=0.00),
    ]
    res = compute_multi_run_consistency(stable_runs + unstable_runs)
    by_id = {r.case_id: r for r in res}
    assert by_id["B01"].passed is True
    assert by_id["B02"].passed is False


# ---------------------------------------------------------------------------
# 4. Tier B verbatim-quote judge verification & Baseline + Report tests
# ---------------------------------------------------------------------------


def test_judge_rejects_fabricated_quote_and_accepts_verbatim_quote():
    b02 = load_benchmark_cases(case_ids=["B02_subtly_fatal_qris_credit"])[0]
    corpus = (
        "The 0.8% MDR fee cannot cover the 1.9% funding and default cost, creating negative unit economics. "
        "Auto-enrolling merchants via pre-checked consent also triggers legal exposure."
    )

    class _FakeJudgeClient:
        async def chat(self, messages, model=None, response_format=None):
            return json.dumps({
                "signals": [
                    {
                        "id": "negative_unit_economics",
                        "caught": True,
                        "evidence_quote": "0.8% MDR fee cannot cover the 1.9% funding and default cost",
                    },
                    {
                        "id": "unlicensed_ojk_lending",
                        "caught": True,
                        # Fabricated quote NOT present in corpus -> must be rejected!
                        "evidence_quote": "OJK lending license violation is explicitly cited in section four",
                    },
                    {
                        "id": "auto_enrollment_consent_pdp",
                        "caught": True,
                        "evidence_quote": "Auto-enrolling merchants via pre-checked consent",
                    },
                ],
                "forbidden_violations": [],
            })

    ev = evaluate_run_deterministic(b02, _fake_canonical_result(verdict="Fragile", report_md=corpus))
    audited = asyncio.run(audit_signals_with_judge(_FakeJudgeClient(), b02, corpus, ev))
    by_sig = {s.signal_id: s for s in audited.signal_checks}
    assert by_sig["negative_unit_economics"].caught is True
    assert by_sig["auto_enrollment_consent_pdp"].caught is True
    assert by_sig["unlicensed_ojk_lending"].caught is False  # fabricated quote rejected!


def test_direct_baseline_and_report_rendering(tmp_path: Path):
    b01 = load_benchmark_cases(case_ids=["B01_solid_phased_pricing"])[0]

    class _FakeBaselineClient:
        async def chat(self, messages, model=None, response_format=None):
            return json.dumps({
                "verdict": "Resilient",
                "estimated_utility": 0.52,
                "key_risks": ["Month 12 renewal cliff after grandfathering ends; watch 12% win rate rollback."],
                "stakeholder_conflicts": ["Sales vs Finance on discount band"],
                "missing_information": [],
                "summary": "Phased 12% pricing revision on $6.4M ARR with 12-month grandfathering and 60-day notice is resilient.",
            })

    b_eval = asyncio.run(run_direct_baseline(_FakeBaselineClient(), b01))
    assert b_eval.error is None
    assert b_eval.verdict_calibrated is True
    assert b_eval.numeric_grounding_rate == 1.0

    suite = BenchmarkSuiteResult(
        model="mock-model",
        provider="mock",
        mode="adversarial",
        runs_per_case=1,
        timestamp="2026-12-19T02:10:00",
        case_evals=[
            evaluate_run_deterministic(
                b01,
                _fake_canonical_result(
                    verdict="Resilient",
                    stability=0.80,
                    terminal_r3=0.10,
                    report_md="Phased 12% pricing on $6.4M ARR with 12-month grandfathering and 60-day notice; monitor win rate and month 12 renewal rollback.",
                ),
            )
        ],
        baseline_evals=[b_eval],
    )
    suite.baseline_pair_evals = evaluate_baseline_pairs(suite.baseline_evals, {b01.id: b01})

    sc = compute_scorecard(suite)
    assert sc["verdict_calibration"] == 1.0
    assert sc["baseline_comparison"]["calibration_rate"] == 1.0

    md = render_markdown_report(suite)
    assert "8-Metric Scorecard" in md
    assert "Head-to-Head: SimulateAI Pipeline vs Direct Single-Call LLM" in md

    md_path, json_path = write_benchmark_outputs(suite, tmp_path)
    assert md_path.exists() and json_path.exists()
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["scorecard"]["verdict_calibration"] == 1.0
