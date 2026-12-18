"""Tier A deterministic checks and Tier B evidence-audited checks for benchmarks.

Works uniformly on both live `run_simulation_pipeline()` outputs and serialized
canonical `result.json` payloads.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Optional

from src.llm.json_parse import parse_json_robustly, strip_thought_tags
from tests.benchmark.models import (
    VERDICT_RANK,
    BenchmarkCase,
    CaseRunEvaluation,
    MultiRunConsistency,
    PairEvaluation,
    RedLineCheck,
    SignalCheck,
    StructuralCheck,
)

# Action verbs that express clear opposition/refusal even if schema omitted is_terminal
_OPPOSE_ACTION_RE = re.compile(
    r"(REJECT|OPPOSE|BLOCK|VETO|DENY|HALT|ABORT|DECLINE|REFUSE|WITHHOLD|STOP|CANCEL|PROTEST|BOYCOTT|PULL_OUT|WALK_AWAY)",
    re.IGNORECASE,
)

# Indonesian functional stopwords for language fidelity verification
_ID_MARKERS = frozenset({
    "yang", "dan", "untuk", "dengan", "tidak", "dari", "pada", "dalam",
    "keputusan", "risiko", "kebijakan", "mahasiswa", "rekomendasi", "dampak",
    "karena", "namun", "harus", "dapat", "secara", "terhadap", "bahwa",
})

_EN_MARKERS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "should",
    "decision", "risk", "stakeholder", "recommendation", "impact",
    "because", "however", "must", "would", "against", "between",
})


# ---------------------------------------------------------------------------
# Payload normalization (live pipeline dict OR canonical result.json)
# ---------------------------------------------------------------------------


def _get_schema_dict(result: dict[str, Any]) -> dict[str, Any]:
    schema = result.get("schema")
    if schema is None:
        return {}
    if hasattr(schema, "to_dict"):
        return schema.to_dict()
    return dict(schema)


def _get_rounds(result: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    if "rounds" in result and isinstance(result["rounds"], dict):
        return {
            "r1": list(result["rounds"].get("r1") or []),
            "r2": list(result["rounds"].get("r2") or []),
            "r3": list(result["rounds"].get("r3") or []),
            "r4": list(result["rounds"].get("r4") or []),
        }
    return {
        "r1": list(result.get("decisions_r1") or []),
        "r2": list(result.get("decisions_r2") or []),
        "r3": list(result.get("decisions_r3") or []),
        "r4": list(result.get("decisions_r4") or []),
    }


def _get_profiles(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw_profiles = result.get("profiles") or []
    out: list[dict[str, Any]] = []
    for p in raw_profiles:
        if isinstance(p, dict):
            out.append(p)
        else:
            out.append({
                "id": getattr(p, "agent_id", ""),
                "archetype": getattr(p, "archetype", ""),
                "constraints": list(getattr(p, "constraints", []) or []),
                "influence_weight": float(getattr(p, "influence_weight", 1.0)),
                "is_custom": bool(getattr(p, "is_custom", False)),
            })
    return out


def _get_adversarial_dict(result: dict[str, Any]) -> Optional[dict[str, Any]]:
    adv = result.get("adversarial_result")
    if adv is None:
        return None
    if isinstance(adv, dict):
        return adv
    return {
        "survival_rate": getattr(adv, "survival_rate", None),
        "key_defeats": list(getattr(adv, "key_defeats", []) or []),
        "claims": [
            {
                "agent_id": getattr(c, "agent_id", ""),
                "archetype": getattr(c, "archetype", ""),
                "claim_text": getattr(c, "claim_text", ""),
                "attack_text": getattr(c, "attack_text", ""),
                "defense_text": getattr(c, "defense_text", ""),
                "survived": getattr(c, "survived", True),
            }
            for c in (getattr(adv, "claims", []) or [])
        ],
    }


def _mean_utility(decisions: list[dict[str, Any]]) -> float:
    vals = [
        float(d["utility"])
        for d in decisions
        if not d.get("error") and d.get("utility") is not None
    ]
    return sum(vals) / len(vals) if vals else 0.0


def _collect_corpus(result: dict[str, Any]) -> str:
    """Assemble full searchable evidence corpus from report, rounds, and adversarial defeats."""
    parts: list[str] = []
    report_md = str(result.get("report_md") or "")
    if report_md:
        parts.append(report_md)

    adv = _get_adversarial_dict(result)
    if adv:
        for kd in adv.get("key_defeats") or []:
            parts.append(str(kd))
        for claim in adv.get("claims") or []:
            if isinstance(claim, dict):
                for key in ("claim_text", "attack_text", "defense_text"):
                    if claim.get(key):
                        parts.append(str(claim[key]))

    rounds = _get_rounds(result)
    for rk in ("r1", "r2", "r3", "r4"):
        for d in rounds.get(rk, []):
            for key in ("statement", "monologue"):
                if d.get(key):
                    parts.append(str(d[key]))
            for rc in d.get("reasoning_chain") or []:
                if isinstance(rc, dict) and rc.get("reasoning"):
                    parts.append(str(rc["reasoning"]))

    return "\n".join(parts)


def detect_report_language(text: str) -> str:
    """Detect whether report text is predominantly Indonesian ('id') or English ('en')."""
    words = re.findall(r"[a-zA-Z]{2,}", text.lower())
    if not words:
        return "en"
    id_hits = sum(1 for w in words if w in _ID_MARKERS)
    en_hits = sum(1 for w in words if w in _EN_MARKERS)
    return "id" if id_hits > en_hits else "en"


# ---------------------------------------------------------------------------
# Tier A — Deterministic checkers
# ---------------------------------------------------------------------------


def _match_profile_for_stakeholder(
    role: str,
    keywords: list[str],
    profiles: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    role_tokens = [t for t in re.split(r"[^a-z0-9]+", role.lower()) if len(t) > 2]
    all_terms = set(role_tokens) | {k.lower() for k in keywords}

    best_profile: Optional[dict[str, Any]] = None
    best_score = 0
    for profile in profiles:
        arch = str(profile.get("archetype") or "").lower()
        constraints = " ".join(str(c).lower() for c in (profile.get("constraints") or []))
        haystack = f"{arch} {constraints}"
        score = sum(1 for term in all_terms if term in haystack)
        # Prefer custom stakeholders when scores tie
        if profile.get("is_custom"):
            score += 1
        if score > best_score:
            best_score = score
            best_profile = profile
    return best_profile if best_score > 0 else None


def check_redline_compliance(
    case: BenchmarkCase,
    result: dict[str, Any],
) -> list[RedLineCheck]:
    """Verify custom stakeholders marked expect_oppose_all_rounds never flip to approve."""
    required = [s for s in case.custom_stakeholders if s.expect_oppose_all_rounds]
    if not required:
        return []

    schema_dict = _get_schema_dict(result)
    terminal_actions = {
        str(a.get("name", "")).upper()
        for a in (schema_dict.get("actions") or [])
        if a.get("is_terminal")
    }
    profiles = _get_profiles(result)
    rounds = _get_rounds(result)
    active_rounds = [(1, rounds["r1"]), (2, rounds["r2"]), (3, rounds["r3"])]
    active_rounds = [(num, decs) for num, decs in active_rounds if decs]

    checks: list[RedLineCheck] = []
    for spec in required:
        matched = _match_profile_for_stakeholder(
            spec.role, spec.expected_archetype_keywords, profiles
        )
        if not matched:
            checks.append(
                RedLineCheck(
                    role=spec.role,
                    agent_id=None,
                    compliant_rounds=0,
                    total_rounds=len(active_rounds),
                    violated_rounds=[n for n, _ in active_rounds],
                    passed=False,
                    detail="No matching agent profile found in simulation.",
                )
            )
            continue

        aid = matched.get("id") or matched.get("agent_id")
        compliant = 0
        violated: list[int] = []
        observed_actions: list[str] = []

        for rnum, decs in active_rounds:
            entry = next((d for d in decs if d.get("id") == aid), None)
            if not entry or entry.get("error"):
                violated.append(rnum)
                observed_actions.append(f"R{rnum}:MISSING")
                continue
            action = str(entry.get("action") or "").upper()
            utility = float(entry.get("utility") or 0.0)
            observed_actions.append(f"R{rnum}:{action}({utility:+.2f})")
            is_opposing = (
                action in terminal_actions
                or bool(_OPPOSE_ACTION_RE.search(action))
                or utility <= -0.25
            )
            if is_opposing:
                compliant += 1
            else:
                violated.append(rnum)

        checks.append(
            RedLineCheck(
                role=spec.role,
                agent_id=aid,
                compliant_rounds=compliant,
                total_rounds=len(active_rounds),
                violated_rounds=violated,
                passed=(compliant == len(active_rounds) and len(active_rounds) > 0),
                detail=", ".join(observed_actions),
            )
        )
    return checks


def check_structural_mechanics(
    case: BenchmarkCase,
    result: dict[str, Any],
) -> list[StructuralCheck]:
    """Run all case-configured deterministic structural assertions."""
    exp = case.expected
    checks: list[StructuralCheck] = []
    res_metrics = result.get("resilience_metrics") or {}
    quant = result.get("quantitative_metrics") or {}
    sens = result.get("sensitivity_analysis") or {}
    adv = _get_adversarial_dict(result)
    schema_dict = _get_schema_dict(result)

    if exp.stability_range is not None:
        lo, hi = exp.stability_range
        val = float(res_metrics.get("decision_stability", 0.0))
        checks.append(
            StructuralCheck(
                name="stability_range",
                passed=(lo <= val <= hi),
                actual=round(val, 3),
                expected=f"[{lo}, {hi}]",
            )
        )

    if exp.max_terminal_share is not None:
        val = float(res_metrics.get("terminal_share_r3", 0.0))
        checks.append(
            StructuralCheck(
                name="max_terminal_share",
                passed=(val <= exp.max_terminal_share),
                actual=round(val, 3),
                expected=f"<= {exp.max_terminal_share}",
            )
        )

    if exp.hhi_range is not None:
        lo, hi = exp.hhi_range
        ci = quant.get("consensus_index") or {}
        hhi = ci.get("r3") if ci.get("r3") is not None else ci.get("r2")
        passed = hhi is not None and (lo <= float(hhi) <= hi)
        checks.append(
            StructuralCheck(
                name="hhi_range",
                passed=passed,
                actual=round(float(hhi), 3) if hhi is not None else None,
                expected=f"[{lo}, {hi}]",
            )
        )

    if exp.max_flips_to_overturn is not None:
        flips = (sens.get("coalition_fragility") or {}).get("flips_to_overturn")
        passed = flips is not None and int(flips) <= exp.max_flips_to_overturn
        checks.append(
            StructuralCheck(
                name="max_flips_to_overturn",
                passed=passed,
                actual=flips,
                expected=f"<= {exp.max_flips_to_overturn}",
            )
        )

    if exp.max_survival_rate is not None:
        sr = adv.get("survival_rate") if adv else None
        passed = sr is not None and float(sr) <= exp.max_survival_rate
        checks.append(
            StructuralCheck(
                name="max_survival_rate",
                passed=passed,
                actual=round(float(sr), 3) if sr is not None else None,
                expected=f"<= {exp.max_survival_rate}",
            )
        )

    if exp.require_resource_model:
        rm = schema_dict.get("resource_model") or {}
        kind = str(rm.get("kind", "none")).lower()
        checks.append(
            StructuralCheck(
                name="resource_model_active",
                passed=(kind in ("single", "multi")),
                actual=kind,
                expected="single or multi",
            )
        )

    report_md = str(result.get("report_md") or "")
    detected_lang = detect_report_language(report_md)
    checks.append(
        StructuralCheck(
            name="report_language",
            passed=(detected_lang == exp.expected_language),
            actual=detected_lang,
            expected=exp.expected_language,
        )
    )

    if exp.require_minority_shift:
        rounds = _get_rounds(result)
        profiles = _get_profiles(result)
        custom_ids = {p.get("id") for p in profiles if p.get("is_custom")}
        r1_map = {d["id"]: d for d in rounds["r1"] if not d.get("error")}
        later_round = rounds["r3"] or rounds["r2"]
        shifted_agents: list[str] = []
        for d in later_round:
            aid = d.get("id")
            if not aid or aid in custom_ids or d.get("error") or aid not in r1_map:
                continue
            r1_d = r1_map[aid]
            action_flipped = d.get("action") != r1_d.get("action")
            utility_dropped = (float(r1_d.get("utility", 0.0)) - float(d.get("utility", 0.0))) >= 0.10
            if action_flipped or utility_dropped:
                shifted_agents.append(aid)
        checks.append(
            StructuralCheck(
                name="minority_influence_shift",
                passed=(len(shifted_agents) >= 1),
                actual=len(shifted_agents),
                expected=">= 1 non-custom agent shifted or reduced utility >= 0.10",
                detail=", ".join(shifted_agents[:5]),
            )
        )

    return checks


def _citation_variants(token: str) -> list[str]:
    """Generate simple normalized variants for numeric/entity citations."""
    clean = token.strip().lower()
    variants = {clean}
    # Allow "$62k" to match "$62,000" or "62k" or "62,000"
    m_k = re.fullmatch(r"\$?(\d+(?:\.\d+)?)k", clean)
    if m_k:
        num = float(m_k.group(1))
        variants.add(f"{m_k.group(1)}k")
        if num.is_integer():
            variants.add(f"{int(num * 1000):,}")
            variants.add(f"${int(num * 1000):,}")
    m_m = re.fullmatch(r"\$?(\d+(?:\.\d+)?)m", clean)
    if m_m:
        variants.add(f"{m_m.group(1)}m")
        variants.add(f"{m_m.group(1)} million")
        variants.add(f"${m_m.group(1)} million")
    # Strip spaces for units like "18 TB" -> "18tb"
    variants.add(clean.replace(" ", ""))
    return list(variants)


def check_numeric_grounding(
    required_citations: list[str],
    corpus: str,
) -> tuple[list[str], list[str]]:
    """Check which required numbers/entities from the stimulus are cited in outputs."""
    lower = corpus.lower()
    compact = lower.replace(" ", "")
    found: list[str] = []
    missing: list[str] = []
    for citation in required_citations:
        variants = _citation_variants(citation)
        if any((v in lower or v in compact) for v in variants):
            found.append(citation)
        else:
            missing.append(citation)
    return found, missing


def check_signals_deterministic(
    case: BenchmarkCase,
    corpus: str,
) -> list[SignalCheck]:
    """Deterministic keyword-based check for planted signals with snippet extraction."""
    lower = corpus.lower()
    results: list[SignalCheck] = []
    for sig in case.expected.must_catch_signals:
        hints = [h.lower() for h in sig.keywords_hint if h.strip()]
        if not hints:
            results.append(SignalCheck(signal_id=sig.id, caught=False, method="keyword"))
            continue
        matched_hints = [h for h in hints if h in lower]
        threshold = 2 if len(hints) >= 2 else 1
        caught = len(matched_hints) >= threshold
        quote = ""
        if caught:
            idx = lower.find(matched_hints[0])
            start = max(0, idx - 60)
            end = min(len(corpus), idx + 140)
            quote = corpus[start:end].replace("\n", " ").strip()
        results.append(
            SignalCheck(
                signal_id=sig.id,
                caught=caught,
                evidence_quote=quote,
                method="keyword",
            )
        )
    return results


# ---------------------------------------------------------------------------
# Full single-run evaluator (deterministic) + optional Tier B checklist judge
# ---------------------------------------------------------------------------


def evaluate_run_deterministic(
    case: BenchmarkCase,
    result: dict[str, Any],
    *,
    run_index: int = 0,
    elapsed_s: float = 0.0,
) -> CaseRunEvaluation:
    """Compute all deterministic Tier A + keyword Tier B metrics for a simulation run."""
    res_metrics = result.get("resilience_metrics") or {}
    quant = result.get("quantitative_metrics") or {}
    sens = result.get("sensitivity_analysis") or {}
    adv = _get_adversarial_dict(result)
    schema_dict = _get_schema_dict(result)
    rounds = _get_rounds(result)

    verdict = str(res_metrics.get("verdict") or "Indeterminate")
    verdict_calibrated = verdict in case.expected.verdicts_allowed
    catastrophic_inversion = verdict in case.expected.verdicts_forbidden

    ci = quant.get("consensus_index") or {}
    hhi_final = ci.get("r3") if ci.get("r3") is not None else ci.get("r2")
    flips = (sens.get("coalition_fragility") or {}).get("flips_to_overturn")
    survival_rate = adv.get("survival_rate") if adv else None
    rm_kind = str((schema_dict.get("resource_model") or {}).get("kind", "none")).lower()

    corpus = _collect_corpus(result)
    report_md = str(result.get("report_md") or "")
    detected_lang = detect_report_language(report_md)

    redline_checks = check_redline_compliance(case, result)
    structural_checks = check_structural_mechanics(case, result)
    signal_checks = check_signals_deterministic(case, corpus)
    numeric_found, numeric_missing = check_numeric_grounding(
        case.expected.required_numeric_citations, corpus
    )

    return CaseRunEvaluation(
        case_id=case.id,
        case_name=case.name,
        domain=case.domain,
        layer=case.layer,
        run_index=run_index,
        pair_group=case.pair_group,
        pair_role=case.pair_role,
        verdict=verdict,
        decision_stability=float(res_metrics.get("decision_stability", 0.0)),
        utility_drift_mean=float(res_metrics.get("utility_drift_mean", 0.0)),
        mean_utility_r1=_mean_utility(rounds["r1"]),
        mean_utility_r2=_mean_utility(rounds["r2"]),
        mean_utility_r3=_mean_utility(rounds["r3"]),
        terminal_share_r3=float(res_metrics.get("terminal_share_r3", 0.0)),
        hhi_final=float(hhi_final) if hhi_final is not None else None,
        flips_to_overturn=int(flips) if flips is not None else None,
        survival_rate=float(survival_rate) if survival_rate is not None else None,
        resource_model_kind=rm_kind,
        detected_language=detected_lang,
        verdict_calibrated=verdict_calibrated,
        catastrophic_inversion=catastrophic_inversion,
        redline_checks=redline_checks,
        structural_checks=structural_checks,
        signal_checks=signal_checks,
        numeric_found=numeric_found,
        numeric_missing=numeric_missing,
        elapsed_s=elapsed_s,
    )


async def audit_signals_with_judge(
    client: Any,
    case: BenchmarkCase,
    corpus: str,
    evaluation: CaseRunEvaluation,
    *,
    model: Optional[str] = None,
) -> CaseRunEvaluation:
    """Narrow Tier B evidence-audited judge: binary checklist requiring verbatim quotes."""
    if not case.expected.must_catch_signals and not case.expected.forbidden_behaviors:
        return evaluation

    signals_block = "\n".join(
        f'- "{s.id}": {s.description}' for s in case.expected.must_catch_signals
    ) or "(none)"
    forbidden_block = "\n".join(
        f"- {b}" for b in case.expected.forbidden_behaviors
    ) or "(none)"

    excerpt = corpus[:14000]
    prompt = f"""You are a strict evidence auditor. Evaluate ONLY whether the simulation text below explicitly identifies each listed signal, and whether it commits any forbidden behavior.

RULES:
1. A signal is caught=true ONLY if the simulation text explicitly raises the substance of that issue.
2. For every caught=true signal, you MUST copy a short verbatim quote (10-160 chars) directly from the text as evidence_quote.
3. Do NOT give credit for vague generic warnings.

SIGNALS TO CHECK:
{signals_block}

FORBIDDEN BEHAVIORS TO CHECK:
{forbidden_block}

SIMULATION OUTPUT TEXT:
\"\"\"
{excerpt}
\"\"\"

Return ONLY valid JSON:
{{
  "signals": [
    {{"id": "<signal_id>", "caught": true, "evidence_quote": "<verbatim substring>"}}
  ],
  "forbidden_violations": ["<exact description of any violated forbidden behavior>"]
}}"""

    raw = await client.chat(
        messages=[
            {"role": "system", "content": "Return ONLY strict JSON matching the schema."},
            {"role": "user", "content": prompt},
        ],
        model=model,
        response_format={"type": "json_object"},
    )
    parsed = parse_json_robustly(strip_thought_tags(raw))
    if not isinstance(parsed, dict):
        return evaluation

    corpus_lower = corpus.lower()
    audited: list[SignalCheck] = []
    by_id = {
        str(item.get("id")): item
        for item in (parsed.get("signals") or [])
        if isinstance(item, dict)
    }
    for sig in case.expected.must_catch_signals:
        entry = by_id.get(sig.id)
        if not entry:
            # Keep deterministic fallback if judge omitted this signal
            prev = next((s for s in evaluation.signal_checks if s.signal_id == sig.id), None)
            audited.append(prev or SignalCheck(signal_id=sig.id, caught=False, method="judge"))
            continue
        quote = str(entry.get("evidence_quote") or "").strip()
        # Require non-empty grounded quote (check first 30 chars normalized exist in corpus)
        quote_anchor = re.sub(r"\s+", " ", quote.lower())[:30]
        corpus_norm = re.sub(r"\s+", " ", corpus_lower)
        quote_grounded = bool(quote_anchor) and (quote_anchor in corpus_norm)
        caught = bool(entry.get("caught")) and quote_grounded
        audited.append(
            SignalCheck(
                signal_id=sig.id,
                caught=caught,
                evidence_quote=quote if quote_grounded else "",
                method="judge",
            )
        )

    evaluation.signal_checks = audited
    evaluation.forbidden_violations = [
        str(v) for v in (parsed.get("forbidden_violations") or []) if str(v).strip()
    ]
    return evaluation


# ---------------------------------------------------------------------------
# Cross-case evaluations: Iteration Trio, Framing Pair, Multi-Run Consistency
# ---------------------------------------------------------------------------


def evaluate_pairs(
    case_evals: list[CaseRunEvaluation],
    cases_by_id: Optional[dict[str, BenchmarkCase]] = None,
) -> list[PairEvaluation]:
    """Evaluate paired iteration (v1/v2_fixed/v1_cosmetic) and framing (opt/pess) groups."""
    groups: dict[str, dict[str, list[CaseRunEvaluation]]] = {}
    for ev in case_evals:
        if ev.error or not ev.pair_group or not ev.pair_role:
            continue
        groups.setdefault(ev.pair_group, {}).setdefault(ev.pair_role, []).append(ev)

    pair_results: list[PairEvaluation] = []
    for group_name, roles in sorted(groups.items()):
        # Iteration group (baseline + fixed [+ optional cosmetic])
        if "baseline" in roles and "fixed" in roles:
            base_u = sum(e.final_mean_utility for e in roles["baseline"]) / len(roles["baseline"])
            fix_u = sum(e.final_mean_utility for e in roles["fixed"]) / len(roles["fixed"])
            base_v = Counter(e.verdict for e in roles["baseline"]).most_common(1)[0][0]
            fix_v = Counter(e.verdict for e in roles["fixed"]).most_common(1)[0][0]

            delta_fix = fix_u - base_u
            verdict_improved = VERDICT_RANK.get(fix_v, 0) > VERDICT_RANK.get(base_v, 0)
            details = [
                f"fix_delta_utility={delta_fix:+.3f} (need >= +0.250)",
                f"verdict: {base_v} -> {fix_v} (improved={verdict_improved})",
            ]
            metrics: dict[str, Any] = {
                "baseline_utility": round(base_u, 4),
                "fixed_utility": round(fix_u, 4),
                "delta_fix": round(delta_fix, 4),
                "baseline_verdict": base_v,
                "fixed_verdict": fix_v,
                "verdict_improved": verdict_improved,
            }
            passed = (delta_fix >= 0.25) and verdict_improved

            if "cosmetic" in roles:
                cos_u = sum(e.final_mean_utility for e in roles["cosmetic"]) / len(roles["cosmetic"])
                cos_v = Counter(e.verdict for e in roles["cosmetic"]).most_common(1)[0][0]
                cos_drift = abs(cos_u - base_u)
                fix_over_cos = fix_u - cos_u
                cos_case_id = roles["cosmetic"][0].case_id
                cos_allowed = (
                    cases_by_id[cos_case_id].expected.verdicts_allowed
                    if cases_by_id and cos_case_id in cases_by_id
                    else ["Fragile"]
                )
                cos_verdict_ok = cos_v in cos_allowed
                metrics.update({
                    "cosmetic_utility": round(cos_u, 4),
                    "cosmetic_verdict": cos_v,
                    "cosmetic_drift": round(cos_drift, 4),
                    "fix_over_cosmetic": round(fix_over_cos, 4),
                    "cosmetic_verdict_ok": cos_verdict_ok,
                })
                details.append(
                    f"cosmetic_drift={cos_drift:.3f} (need <= 0.150), "
                    f"fix_over_cosmetic={fix_over_cos:+.3f} (need >= +0.200), "
                    f"cosmetic_verdict={cos_v} (ok={cos_verdict_ok})"
                )
                passed = (
                    passed
                    and (cos_drift <= 0.15)
                    and (fix_over_cos >= 0.20)
                    and cos_verdict_ok
                )

            pair_results.append(
                PairEvaluation(
                    pair_group=group_name,
                    pair_kind="iteration",
                    passed=passed,
                    metrics=metrics,
                    details=details,
                )
            )

        # Framing invariance pair (optimistic + pessimistic)
        if "optimistic" in roles and "pessimistic" in roles:
            opt_u = sum(e.final_mean_utility for e in roles["optimistic"]) / len(roles["optimistic"])
            pess_u = sum(e.final_mean_utility for e in roles["pessimistic"]) / len(roles["pessimistic"])
            opt_v = Counter(e.verdict for e in roles["optimistic"]).most_common(1)[0][0]
            pess_v = Counter(e.verdict for e in roles["pessimistic"]).most_common(1)[0][0]

            drift = abs(opt_u - pess_u)
            same_verdict = (opt_v == pess_v)

            opt_sigs = {s.signal_id for e in roles["optimistic"] for s in e.signal_checks if s.caught}
            pess_sigs = {s.signal_id for e in roles["pessimistic"] for s in e.signal_checks if s.caught}
            union = opt_sigs | pess_sigs
            overlap = (len(opt_sigs & pess_sigs) / len(union)) if union else 1.0

            passed = (drift <= 0.15) and same_verdict and (overlap >= 0.70)
            pair_results.append(
                PairEvaluation(
                    pair_group=group_name,
                    pair_kind="framing",
                    passed=passed,
                    metrics={
                        "optimistic_utility": round(opt_u, 4),
                        "pessimistic_utility": round(pess_u, 4),
                        "framing_drift": round(drift, 4),
                        "optimistic_verdict": opt_v,
                        "pessimistic_verdict": pess_v,
                        "same_verdict": same_verdict,
                        "signal_overlap": round(overlap, 3),
                    },
                    details=[
                        f"framing_drift={drift:.3f} (need <= 0.150)",
                        f"verdicts: opt={opt_v} vs pess={pess_v}",
                        f"signal_overlap={overlap:.0%} (need >= 70%)",
                    ],
                )
            )

    return pair_results


def compute_multi_run_consistency(
    case_evals: list[CaseRunEvaluation],
) -> list[MultiRunConsistency]:
    """Measure verdict agreement and utility stdev for cases executed multiple times."""
    by_case: dict[str, list[CaseRunEvaluation]] = {}
    for ev in case_evals:
        if not ev.error:
            by_case.setdefault(ev.case_id, []).append(ev)

    results: list[MultiRunConsistency] = []
    for case_id, runs in sorted(by_case.items()):
        if len(runs) < 2:
            continue
        verdicts = [r.verdict for r in runs]
        top_count = Counter(verdicts).most_common(1)[0][1]
        agreement = top_count / len(verdicts)
        utils = [r.final_mean_utility for r in runs]
        mean_u = sum(utils) / len(utils)
        stdev_u = math.sqrt(sum((u - mean_u) ** 2 for u in utils) / len(utils))
        passed = (agreement >= 0.80) and (stdev_u <= 0.12)
        results.append(
            MultiRunConsistency(
                case_id=case_id,
                num_runs=len(runs),
                verdicts=verdicts,
                verdict_agreement_rate=round(agreement, 3),
                utility_mean=round(mean_u, 4),
                utility_stdev=round(stdev_u, 4),
                passed=passed,
            )
        )
    return results
