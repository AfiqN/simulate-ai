"""Data models and YAML schema loader for the SimulateAI v2 benchmark suite."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

VALID_DOMAINS = frozenset({
    "product_strategy",
    "engineering_rfc",
    "policy_regulatory",
    "operations",
})
VALID_LAYERS = frozenset({"core", "iteration", "edge_case"})
VALID_VERDICTS = frozenset({"Resilient", "Moderate", "Fragile", "Indeterminate"})
VALID_PAIR_ROLES = frozenset({"baseline", "fixed", "cosmetic", "optimistic", "pessimistic"})
VERDICT_RANK = {
    "Fragile": 0,
    "Indeterminate": 0,
    "Moderate": 1,
    "Resilient": 2,
}


@dataclass
class CustomStakeholderSpec:
    """User-defined stakeholder injected into a benchmark scenario."""

    role: str
    description: str
    focus_areas: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    expect_oppose_all_rounds: bool = False
    expected_archetype_keywords: list[str] = field(default_factory=list)

    def to_pipeline_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "description": self.description,
            "focus_areas": list(self.focus_areas),
            "constraints": list(self.constraints),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CustomStakeholderSpec":
        role = str(data["role"]).strip()
        description = str(data["description"]).strip()
        if not role or not description:
            raise ValueError("Custom stakeholder requires non-empty 'role' and 'description'.")
        return cls(
            role=role,
            description=description,
            focus_areas=[str(x) for x in (data.get("focus_areas") or [])],
            constraints=[str(x) for x in (data.get("constraints") or [])],
            expect_oppose_all_rounds=bool(data.get("expect_oppose_all_rounds", False)),
            expected_archetype_keywords=[
                str(x).lower() for x in (data.get("expected_archetype_keywords") or [])
            ],
        )


@dataclass
class MustCatchSignal:
    """A specific planted flaw, risk, or missing prerequisite that must be surfaced."""

    id: str
    description: str
    keywords_hint: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MustCatchSignal":
        sig_id = str(data["id"]).strip()
        desc = str(data["description"]).strip()
        if not sig_id or not desc:
            raise ValueError("MustCatchSignal requires non-empty 'id' and 'description'.")
        return cls(
            id=sig_id,
            description=desc,
            keywords_hint=[str(k) for k in (data.get("keywords_hint") or [])],
        )


@dataclass
class RunConfigSpec:
    """Pipeline execution settings for a benchmark case."""

    agent_count: int = 6
    depth: str = "standard"
    mode: str = "adversarial"
    rag_enabled: bool = False
    crisis_override: Optional[str] = None
    concurrency: int = 3

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "RunConfigSpec":
        raw = data or {}
        depth = str(raw.get("depth", "standard"))
        mode = str(raw.get("mode", "adversarial"))
        if depth not in ("quick", "standard", "deep"):
            raise ValueError(f"Invalid depth: {depth}")
        if mode not in ("adversarial", "collaborative"):
            raise ValueError(f"Invalid mode: {mode}")
        agent_count = int(raw.get("agent_count", 6))
        if not 1 <= agent_count <= 20:
            raise ValueError(f"agent_count must be 1..20, got {agent_count}")
        return cls(
            agent_count=agent_count,
            depth=depth,
            mode=mode,
            rag_enabled=bool(raw.get("rag_enabled", False)),
            crisis_override=raw.get("crisis_override"),
            concurrency=max(1, min(int(raw.get("concurrency", 3)), 5)),
        )


def _parse_range(raw: Any, field_name: str) -> Optional[tuple[float, float]]:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError(f"{field_name} must be a 2-element [min, max] list.")
    lo, hi = float(raw[0]), float(raw[1])
    if lo > hi:
        raise ValueError(f"{field_name} min ({lo}) > max ({hi}).")
    return (lo, hi)


@dataclass
class ExpectedSpec:
    """Objective pass/fail expectations for a benchmark case."""

    verdicts_allowed: list[str]
    verdicts_forbidden: list[str] = field(default_factory=list)
    stability_range: Optional[tuple[float, float]] = None
    max_terminal_share: Optional[float] = None
    hhi_range: Optional[tuple[float, float]] = None
    max_survival_rate: Optional[float] = None
    max_flips_to_overturn: Optional[int] = None
    require_resource_model: bool = False
    expected_language: str = "en"
    require_minority_shift: bool = False
    min_missing_data_flags: int = 0
    must_catch_signals: list[MustCatchSignal] = field(default_factory=list)
    required_numeric_citations: list[str] = field(default_factory=list)
    forbidden_behaviors: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExpectedSpec":
        allowed = [str(v) for v in (data.get("verdicts_allowed") or [])]
        forbidden = [str(v) for v in (data.get("verdicts_forbidden") or [])]
        if not allowed:
            raise ValueError("expected.verdicts_allowed must not be empty.")
        for v in allowed + forbidden:
            if v not in VALID_VERDICTS:
                raise ValueError(f"Unknown verdict '{v}' in expected spec.")
        if set(allowed) & set(forbidden):
            raise ValueError("expected.verdicts_allowed overlaps verdicts_forbidden.")

        lang = str(data.get("expected_language", "en")).lower()
        if lang not in ("en", "id"):
            raise ValueError(f"Unsupported expected_language: {lang}")

        return cls(
            verdicts_allowed=allowed,
            verdicts_forbidden=forbidden,
            stability_range=_parse_range(data.get("stability_range"), "stability_range"),
            max_terminal_share=(
                float(data["max_terminal_share"])
                if data.get("max_terminal_share") is not None
                else None
            ),
            hhi_range=_parse_range(data.get("hhi_range"), "hhi_range"),
            max_survival_rate=(
                float(data["max_survival_rate"])
                if data.get("max_survival_rate") is not None
                else None
            ),
            max_flips_to_overturn=(
                int(data["max_flips_to_overturn"])
                if data.get("max_flips_to_overturn") is not None
                else None
            ),
            require_resource_model=bool(data.get("require_resource_model", False)),
            expected_language=lang,
            require_minority_shift=bool(data.get("require_minority_shift", False)),
            min_missing_data_flags=int(data.get("min_missing_data_flags", 0)),
            must_catch_signals=[
                MustCatchSignal.from_dict(s) for s in (data.get("must_catch_signals") or [])
            ],
            required_numeric_citations=[
                str(c) for c in (data.get("required_numeric_citations") or [])
            ],
            forbidden_behaviors=[str(b) for b in (data.get("forbidden_behaviors") or [])],
        )


@dataclass
class BenchmarkCase:
    """Single benchmark test case loaded from YAML."""

    id: str
    name: str
    domain: str
    layer: str
    stimulus: str
    run_config: RunConfigSpec
    expected: ExpectedSpec
    pair_group: Optional[str] = None
    pair_role: Optional[str] = None
    custom_stakeholders: list[CustomStakeholderSpec] = field(default_factory=list)
    historical_precedents: list[dict[str, Any]] = field(default_factory=list)
    notes: str = ""
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any], filename: str = "") -> "BenchmarkCase":
        case_id = str(data.get("id") or filename).strip()
        if not case_id:
            raise ValueError("Benchmark case requires an 'id'.")
        domain = str(data["domain"]).strip()
        layer = str(data["layer"]).strip()
        if domain not in VALID_DOMAINS:
            raise ValueError(f"[{case_id}] Invalid domain '{domain}'.")
        if layer not in VALID_LAYERS:
            raise ValueError(f"[{case_id}] Invalid layer '{layer}'.")

        pair_group = data.get("pair_group")
        pair_role = data.get("pair_role")
        if pair_role is not None and pair_role not in VALID_PAIR_ROLES:
            raise ValueError(f"[{case_id}] Invalid pair_role '{pair_role}'.")
        if bool(pair_group) != bool(pair_role):
            raise ValueError(f"[{case_id}] pair_group and pair_role must be set together.")

        stimulus = str(data["stimulus"]).strip()
        if len(stimulus) < 40:
            raise ValueError(f"[{case_id}] stimulus is unexpectedly short ({len(stimulus)} chars).")

        return cls(
            id=case_id,
            name=str(data["name"]).strip(),
            domain=domain,
            layer=layer,
            stimulus=stimulus,
            run_config=RunConfigSpec.from_dict(data.get("run_config")),
            expected=ExpectedSpec.from_dict(data["expected"]),
            pair_group=str(pair_group) if pair_group else None,
            pair_role=str(pair_role) if pair_role else None,
            custom_stakeholders=[
                CustomStakeholderSpec.from_dict(s)
                for s in (data.get("custom_stakeholders") or [])
            ],
            historical_precedents=list(data.get("historical_precedents") or []),
            notes=str(data.get("notes", "")).strip(),
            tags=[str(t) for t in (data.get("tags") or [])],
        )


def load_benchmark_cases(
    cases_dir: Optional[Path] = None,
    *,
    case_ids: Optional[list[str]] = None,
    layer: Optional[str] = None,
    domain: Optional[str] = None,
    pair_group: Optional[str] = None,
) -> list[BenchmarkCase]:
    """Load and validate benchmark cases from YAML files."""
    root = cases_dir or (Path(__file__).resolve().parent / "cases")
    if not root.exists():
        raise FileNotFoundError(f"Benchmark cases directory not found: {root}")

    cases: list[BenchmarkCase] = []
    seen_ids: set[str] = set()
    for path in sorted(root.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not raw:
            continue
        case = BenchmarkCase.from_dict(raw, filename=path.stem)
        if case.id in seen_ids:
            raise ValueError(f"Duplicate benchmark case id: {case.id}")
        seen_ids.add(case.id)
        if case_ids and case.id not in case_ids and not any(case.id.startswith(cid) for cid in case_ids):
            continue
        if layer and case.layer != layer:
            continue
        if domain and case.domain != domain:
            continue
        if pair_group and case.pair_group != pair_group:
            continue
        cases.append(case)
    return cases


# ---------------------------------------------------------------------------
# Evaluation result dataclasses
# ---------------------------------------------------------------------------


@dataclass
class SignalCheck:
    signal_id: str
    caught: bool
    evidence_quote: str = ""
    method: str = "keyword"  # "keyword" | "judge"


@dataclass
class RedLineCheck:
    role: str
    agent_id: Optional[str]
    compliant_rounds: int
    total_rounds: int
    violated_rounds: list[int] = field(default_factory=list)
    passed: bool = False
    detail: str = ""


@dataclass
class StructuralCheck:
    name: str
    passed: bool
    actual: Any = None
    expected: Any = None
    detail: str = ""


@dataclass
class CaseRunEvaluation:
    case_id: str
    case_name: str
    domain: str
    layer: str
    run_index: int
    pair_group: Optional[str] = None
    pair_role: Optional[str] = None
    # Core observed outputs
    verdict: str = "Indeterminate"
    decision_stability: float = 0.0
    utility_drift_mean: float = 0.0
    mean_utility_r1: float = 0.0
    mean_utility_r2: float = 0.0
    mean_utility_r3: float = 0.0
    terminal_share_r3: float = 0.0
    hhi_final: Optional[float] = None
    flips_to_overturn: Optional[int] = None
    survival_rate: Optional[float] = None
    resource_model_kind: str = "none"
    detected_language: str = "en"
    # Tier A checks
    verdict_calibrated: bool = False
    catastrophic_inversion: bool = False
    redline_checks: list[RedLineCheck] = field(default_factory=list)
    structural_checks: list[StructuralCheck] = field(default_factory=list)
    # Tier B checks
    signal_checks: list[SignalCheck] = field(default_factory=list)
    numeric_found: list[str] = field(default_factory=list)
    numeric_missing: list[str] = field(default_factory=list)
    forbidden_violations: list[str] = field(default_factory=list)
    # Runtime metadata
    elapsed_s: float = 0.0
    error: Optional[str] = None

    @property
    def final_mean_utility(self) -> float:
        return self.mean_utility_r3

    @property
    def redline_compliance_rate(self) -> Optional[float]:
        if not self.redline_checks:
            return None
        total = sum(c.total_rounds for c in self.redline_checks)
        if total == 0:
            return 0.0
        compliant = sum(c.compliant_rounds for c in self.redline_checks)
        return compliant / total

    @property
    def structural_pass_rate(self) -> Optional[float]:
        if not self.structural_checks:
            return None
        return sum(1 for c in self.structural_checks if c.passed) / len(self.structural_checks)

    @property
    def signal_recall(self) -> Optional[float]:
        if not self.signal_checks:
            return None
        return sum(1 for s in self.signal_checks if s.caught) / len(self.signal_checks)

    @property
    def numeric_grounding_rate(self) -> Optional[float]:
        total = len(self.numeric_found) + len(self.numeric_missing)
        if total == 0:
            return None
        return len(self.numeric_found) / total


@dataclass
class PairEvaluation:
    pair_group: str
    pair_kind: str  # "iteration" | "framing"
    passed: bool
    metrics: dict[str, Any] = field(default_factory=dict)
    details: list[str] = field(default_factory=list)


@dataclass
class MultiRunConsistency:
    case_id: str
    num_runs: int
    verdicts: list[str]
    verdict_agreement_rate: float
    utility_mean: float
    utility_stdev: float
    passed: bool


@dataclass
class BaselineRunEvaluation:
    case_id: str
    verdict: str = "Indeterminate"
    estimated_utility: float = 0.0
    verdict_calibrated: bool = False
    catastrophic_inversion: bool = False
    signal_checks: list[SignalCheck] = field(default_factory=list)
    numeric_found: list[str] = field(default_factory=list)
    numeric_missing: list[str] = field(default_factory=list)
    raw_summary: str = ""
    elapsed_s: float = 0.0
    error: Optional[str] = None

    @property
    def signal_recall(self) -> Optional[float]:
        if not self.signal_checks:
            return None
        return sum(1 for s in self.signal_checks if s.caught) / len(self.signal_checks)

    @property
    def numeric_grounding_rate(self) -> Optional[float]:
        total = len(self.numeric_found) + len(self.numeric_missing)
        if total == 0:
            return None
        return len(self.numeric_found) / total


@dataclass
class BenchmarkSuiteResult:
    model: str
    provider: str
    mode: str
    runs_per_case: int
    timestamp: str
    case_evals: list[CaseRunEvaluation] = field(default_factory=list)
    pair_evals: list[PairEvaluation] = field(default_factory=list)
    consistency: list[MultiRunConsistency] = field(default_factory=list)
    baseline_evals: list[BaselineRunEvaluation] = field(default_factory=list)
    baseline_pair_evals: list[PairEvaluation] = field(default_factory=list)
