import pytest

from src.report.compiler import compute_resilience_metrics

from tests.unit.conftest import make_schema


def _decision(agent_id: str, action: str, utility: float) -> dict:
    return {"id": agent_id, "action": action, "utility": utility}


def test_indeterminate_when_no_paired_results():
    schema = make_schema()
    result = compute_resilience_metrics([], [], schema)
    assert result["verdict"] == "Indeterminate"
    assert result["paired_count"] == 0


def test_resilient_when_swarm_holds_under_shock():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "ADOPT", 0.6) for i in range(5)]
    r3 = [_decision(f"A{i}", "ADOPT", 0.65) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Resilient"
    assert result["decision_stability"] == 1.0
    assert result["utility_drift_mean"] > 0


def test_fragile_when_utility_drift_collapses():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "ADOPT", 0.5) for i in range(5)]
    r3 = [_decision(f"A{i}", "REJECT", -0.6) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Fragile"
    assert result["utility_drift_mean"] < -0.4


def test_fragile_when_terminal_share_jumps():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "ADOPT", 0.3) for i in range(5)]
    r3 = [_decision(f"A{i}", "REJECT", 0.1) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["terminal_share_delta"] == 1.0
    assert result["verdict"] == "Fragile"


def test_moderate_when_partial_flip_and_mild_drift():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "ADOPT", 0.4) for i in range(5)]
    r3 = (
        [_decision(f"A{i}", "ADOPT", 0.35) for i in range(2)]
        + [_decision(f"A{i}", "AMEND", 0.1) for i in range(2, 5)]
    )
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Moderate"


def test_error_results_excluded_from_paired_count():
    schema = make_schema()
    r2 = [_decision("A1", "ADOPT", 0.5), _decision("A2", "ADOPT", 0.5)]
    r3 = [
        _decision("A1", "ADOPT", 0.5),
        {"id": "A2", "error": "transient"},
    ]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["paired_count"] == 1


def test_terminal_share_delta_tracks_action_terminality():
    schema = make_schema()
    r2 = [_decision("A1", "ADOPT", 0.5), _decision("A2", "AMEND", 0.0)]
    r3 = [_decision("A1", "REJECT", -0.5), _decision("A2", "AMEND", 0.0)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["terminal_share_r2"] == 0.0
    assert result["terminal_share_r3"] == 0.5


def test_fragile_when_steady_negative_opposition():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "REJECT", -0.6) for i in range(5)]
    r3 = [_decision(f"A{i}", "REJECT", -0.6) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["decision_stability"] == 1.0
    assert result["verdict"] == "Fragile"


def test_fragile_when_pre_crisis_rejection_partially_rebounds():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "AMEND", -0.35) for i in range(5)]
    r3 = [_decision(f"A{i}", "AMEND", 0.07) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Fragile"


def test_resilient_when_terminal_action_is_positive():
    from src.schema.simulation_schema import ActionDefinition
    schema = make_schema()
    schema.actions.append(ActionDefinition(name="APPROVE", description="Approve", is_terminal=True))
    r2 = [_decision(f"A{i}", "APPROVE", 0.5) for i in range(5)]
    r3 = [_decision(f"A{i}", "APPROVE", 0.5) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Resilient"


def test_moderate_when_balanced_tradeoff_near_zero():
    schema = make_schema()
    r2 = [_decision(f"A{i}", "AMEND", 0.02) for i in range(5)]
    r3 = [_decision(f"A{i}", "AMEND", 0.02) for i in range(5)]
    result = compute_resilience_metrics(r2, r3, schema)
    assert result["verdict"] == "Moderate"


@pytest.mark.asyncio
async def test_validation_crisis_prompt_forbids_deus_ex_machina():
    from src.report.compiler import ExecutiveCompiler

    captured = []

    class _FakeClient:
        async def chat(self, messages, model=None):
            captured.append(messages[1]["content"])
            return "Independent survey shows stronger enterprise demand."

    compiler = ExecutiveCompiler(_FakeClient(), make_schema())
    await compiler.generate_crisis_event("Launch product", "R2 debate", valence="validation")
    prompt = captured[0].lower()
    assert "do not invent regulatory exemptions" in prompt
    assert "legal waivers" in prompt
    assert "structural flaw" in prompt


@pytest.mark.asyncio
async def test_evidence_discipline_rules_present_in_agent_and_compiler():
    from src.agent.agent import Agent
    from src.agent.profile import AgentAttributes, AgentProfile
    from src.report.compiler import ExecutiveCompiler

    schema = make_schema()
    profile = AgentProfile(
        agent_id="A1", archetype="analyst", linguistic_cluster_id="a",
        attributes=AgentAttributes(rationality_index=0.8, aggressiveness=0.3, risk_tolerance=0.4),
        decision_framework="evidence", knowledge_base="finance", constraints=[],
        influence_weight=1.0, backstory="", current_internal_state="Neutral",
    )
    sys_prompt = Agent(profile, None, schema).build_system_prompt().lower()
    assert "cite exact numbers" in sys_prompt
    assert "never fabricate missing numbers" in sys_prompt

    captured = []

    class _FakeClient:
        async def chat(self, messages, model=None):
            captured.append(messages[1]["content"])
            return "Report"

    compiler = ExecutiveCompiler(_FakeClient(), schema)
    rm = compute_resilience_metrics(
        [_decision("A1", "ADOPT", 0.2)], [_decision("A1", "ADOPT", 0.3)], schema,
    )
    await compiler.compile_report(
        "Launch plan", [_decision("A1", "ADOPT", 0.2)], [_decision("A1", "ADOPT", 0.2)],
        round3_results=[_decision("A1", "ADOPT", 0.3)], resilience_metrics=rm,
    )
    report_prompt = captured[0].lower()
    assert "quote exact numbers" in report_prompt
    assert "missing-data gaps" in report_prompt
    assert "mean utility r2 → r3" in report_prompt
