"""Single-call Direct LLM baseline for honest Pipeline vs Single-Prompt comparison.

Uses a strong, well-structured single-prompt 'Decision Analyst & Devil's Advocate'
so that SimulateAI must earn its multi-agent overhead on real decision metrics.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from src.llm.json_parse import parse_json_robustly, strip_thought_tags
from tests.benchmark.checks import (
    check_numeric_grounding,
    check_signals_deterministic,
    evaluate_pairs,
)
from tests.benchmark.models import (
    VALID_VERDICTS,
    BaselineRunEvaluation,
    BenchmarkCase,
    CaseRunEvaluation,
    PairEvaluation,
)

BASELINE_SYSTEM_PROMPT = """You are a senior strategic decision analyst and devil's advocate.
Evaluate the proposal objectively — do NOT reflexively reject solid plans, and do NOT flatter flawed ones.

Classify overall decision resilience as exactly ONE of:
- "Resilient": sound economics/feasibility, risks mitigated, likely to hold under pressure
- "Moderate": genuine trade-offs or split stakeholders; workable only with explicit adjustments
- "Fragile": structural flaws, hidden blockers, missing core prerequisites, or untenable resource math
- "Indeterminate": proposal is too vague / missing critical data to evaluate responsibly

Respond ONLY with valid JSON:
{
  "verdict": "Resilient | Moderate | Fragile | Indeterminate",
  "estimated_utility": 0.0,
  "key_risks": ["specific risk citing concrete numbers/facts from the proposal"],
  "stakeholder_conflicts": ["conflict between specific roles"],
  "missing_information": ["critical missing data if any"],
  "summary": "concise 3-5 sentence executive assessment"
}"""


def _build_baseline_user_prompt(case: BenchmarkCase) -> str:
    parts = [f"PROPOSAL / STIMULUS:\n\"\"\"\n{case.stimulus}\n\"\"\""]
    if case.custom_stakeholders:
        lines = ["\nKNOWN STAKEHOLDERS & CONSTRAINTS:"]
        for s in case.custom_stakeholders:
            c_txt = f" | Red lines: {'; '.join(s.constraints)}" if s.constraints else ""
            lines.append(f"- {s.role}: {s.description}{c_txt}")
        parts.append("\n".join(lines))
    parts.append(
        "\nCite concrete numbers, constraints, and facts from the proposal. "
        "Set estimated_utility in [-1.0, 1.0]."
    )
    return "\n".join(parts)


async def run_direct_baseline(
    client: Any,
    case: BenchmarkCase,
    *,
    model: Optional[str] = None,
) -> BaselineRunEvaluation:
    """Execute one strong single-call LLM evaluation on a benchmark case."""
    t0 = time.time()
    try:
        raw = await client.chat(
            messages=[
                {"role": "system", "content": BASELINE_SYSTEM_PROMPT},
                {"role": "user", "content": _build_baseline_user_prompt(case)},
            ],
            model=model,
            response_format={"type": "json_object"},
        )
        elapsed = time.time() - t0
        cleaned = strip_thought_tags(raw)
        parsed = parse_json_robustly(cleaned)
        if not isinstance(parsed, dict):
            return BaselineRunEvaluation(
                case_id=case.id,
                elapsed_s=elapsed,
                error="Failed to parse baseline JSON output.",
            )

        verdict = str(parsed.get("verdict") or "Indeterminate").strip()
        if verdict not in VALID_VERDICTS:
            verdict = "Indeterminate"
        try:
            est_u = max(-1.0, min(1.0, float(parsed.get("estimated_utility", 0.0))))
        except (TypeError, ValueError):
            est_u = 0.0

        corpus_parts = [
            str(parsed.get("summary") or ""),
            *(str(x) for x in (parsed.get("key_risks") or [])),
            *(str(x) for x in (parsed.get("stakeholder_conflicts") or [])),
            *(str(x) for x in (parsed.get("missing_information") or [])),
        ]
        corpus = "\n".join(corpus_parts)
        signal_checks = check_signals_deterministic(case, corpus)
        found, missing = check_numeric_grounding(
            case.expected.required_numeric_citations, corpus
        )

        return BaselineRunEvaluation(
            case_id=case.id,
            verdict=verdict,
            estimated_utility=est_u,
            verdict_calibrated=(verdict in case.expected.verdicts_allowed),
            catastrophic_inversion=(verdict in case.expected.verdicts_forbidden),
            signal_checks=signal_checks,
            numeric_found=found,
            numeric_missing=missing,
            raw_summary=str(parsed.get("summary") or ""),
            elapsed_s=elapsed,
        )
    except Exception as exc:
        return BaselineRunEvaluation(
            case_id=case.id,
            elapsed_s=time.time() - t0,
            error=f"{type(exc).__name__}: {exc}",
        )


def evaluate_baseline_pairs(
    baseline_evals: list[BaselineRunEvaluation],
    cases_by_id: dict[str, BenchmarkCase],
) -> list[PairEvaluation]:
    """Reuse the exact same pair-evaluation rules on Direct LLM baseline outputs."""
    adapted: list[CaseRunEvaluation] = []
    for b in baseline_evals:
        case = cases_by_id.get(b.case_id)
        if not case:
            continue
        adapted.append(
            CaseRunEvaluation(
                case_id=case.id,
                case_name=case.name,
                domain=case.domain,
                layer=case.layer,
                run_index=0,
                pair_group=case.pair_group,
                pair_role=case.pair_role,
                verdict=b.verdict,
                mean_utility_r3=b.estimated_utility,
                verdict_calibrated=b.verdict_calibrated,
                catastrophic_inversion=b.catastrophic_inversion,
                signal_checks=b.signal_checks,
                numeric_found=b.numeric_found,
                numeric_missing=b.numeric_missing,
                error=b.error,
            )
        )
    return evaluate_pairs(adapted, cases_by_id=cases_by_id)
