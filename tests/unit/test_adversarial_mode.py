"""End-to-end tests for adversarial debate mode."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from src.agent.adversary import ArgumentClaim, AdversarialRoundResult
from src.engine.adversarial import run_adversarial_debate


# --- Helpers ---

class _FakeSchema:
    def __init__(self):
        self.scenario_name = "Test Scenario"
        self.scenario_description = "A test scenario"
        self.verdict_label = "Viability"
        self.evaluation_dimensions = ["impact", "feasibility"]
        self.state_vocabulary = ["optimistic", "skeptical"]
        self.actions = [_FakeAction("SUPPORT", False), _FakeAction("REJECT", True)]

    def action_names(self):
        return [a.name for a in self.actions]


class _FakeAction:
    def __init__(self, name, is_terminal):
        self.name = name
        self.description = f"Action: {name}"
        self.is_terminal = is_terminal


class _FakeAttributes:
    def __init__(self):
        self.aggressiveness = 0.5
        self.risk_tolerance = 0.5
        self.analytical_rigor = 0.7
        self.openness_to_change = 0.5
        self.ideological_commitment = 0.5


class _FakeProfile:
    def __init__(self, agent_id, archetype):
        self.agent_id = agent_id
        self.archetype = archetype
        self.backstory = "Test backstory"
        self.current_internal_state = "neutral"
        self.attributes = _FakeAttributes()


class _FakeAgent:
    def __init__(self, agent_id, archetype):
        self.profile = _FakeProfile(agent_id, archetype)
        self.schema = _FakeSchema()

    async def extract_claims(self, stimulus, r1_decision):
        return [
            {"claim": f"Claim by {self.profile.archetype}", "evidence": "Some evidence"},
            {"claim": f"Second claim by {self.profile.archetype}", "evidence": "More evidence"},
        ]

    async def attack_claims(self, target_claims, target_archetype, stimulus):
        return [
            {"flaw": "This is flawed because...", "counter_evidence": "Counter proof", "severity": "serious"}
            for _ in target_claims
        ]

    async def defend_claims(self, attacked_claims):
        # First claim rebuts, second concedes
        return [
            {"response": "concede", "argument": "", "new_evidence": "", "amended_claim": ""}
            if "Second" in c["claim"]
            else {"response": "rebut", "argument": "My defense argument", "new_evidence": "New concrete proof data", "amended_claim": ""}
            for c in attacked_claims
        ]


def _make_agents(n=3):
    archetypes = ["Innovator", "Skeptic", "Pragmatist", "Regulator", "Consumer"]
    return [_FakeAgent(f"SIM-AGT-{i+1:03d}", archetypes[i % len(archetypes)]) for i in range(n)]


def _make_decisions_r1(agents):
    actions = ["SUPPORT", "REJECT", "SUPPORT", "REJECT", "SUPPORT"]
    return [
        {
            "id": a.profile.agent_id,
            "archetype": a.profile.archetype,
            "action": actions[i % len(actions)],
            "utility": 0.6 - (i * 0.1),
            "utility_dimensions": {"impact": 0.7, "feasibility": 0.5},
            "reasoning_chain": [],
            "monologue": "test",
            "statement": f"Statement from {a.profile.archetype}",
            "new_state": "neutral",
            "duration": 1.0,
        }
        for i, a in enumerate(agents)
    ]


def _make_adversary_map(agents, decisions):
    """Simple round-robin adversary pairing."""
    m = {}
    n = len(agents)
    for i, a in enumerate(agents):
        opponent_idx = (i + 1) % n
        m[a.profile.agent_id] = decisions[opponent_idx]
    return m


# --- Tests ---

class TestArgumentClaim:
    def test_survived_standing(self):
        c = ArgumentClaim(agent_id="A", archetype="X", claim_text="test", evidence="e", status="standing")
        assert c.survived is True

    def test_survived_amended(self):
        c = ArgumentClaim(agent_id="A", archetype="X", claim_text="test", evidence="e", status="amended")
        assert c.survived is True

    def test_defeated(self):
        c = ArgumentClaim(agent_id="A", archetype="X", claim_text="test", evidence="e", status="defeated")
        assert c.survived is False


class TestAdversarialRoundResult:
    def test_survival_rate(self):
        claims = [
            ArgumentClaim(agent_id="A", archetype="X", claim_text="a", evidence="e", status="standing"),
            ArgumentClaim(agent_id="A", archetype="X", claim_text="b", evidence="e", status="defeated"),
            ArgumentClaim(agent_id="B", archetype="Y", claim_text="c", evidence="e", status="amended"),
            ArgumentClaim(agent_id="B", archetype="Y", claim_text="d", evidence="e", status="defeated"),
        ]
        result = AdversarialRoundResult(claims=claims)
        assert result.survival_rate == 0.5
        assert len(result.surviving_claims) == 2
        assert len(result.defeated_claims) == 2

    def test_empty_claims(self):
        result = AdversarialRoundResult(claims=[])
        assert result.survival_rate == 0.0
        assert result.surviving_claims == []
        assert result.defeated_claims == []

    def test_key_defeats_format(self):
        claims = [
            ArgumentClaim(
                agent_id="A", archetype="Skeptic", claim_text="This won't work",
                evidence="e", status="defeated", attack_text="Because it clearly contradicts X"
            ),
        ]
        result = AdversarialRoundResult(claims=claims)
        defeats = result.key_defeats
        assert len(defeats) == 1
        assert "Skeptic" in defeats[0]
        assert "This won't work" in defeats[0]

    def test_to_transcript(self):
        claims = [
            ArgumentClaim(
                agent_id="A", archetype="Innovator", claim_text="This is viable",
                evidence="e", status="standing", attack_text="Maybe not", defense_text="Yes it is"
            ),
            ArgumentClaim(
                agent_id="B", archetype="Skeptic", claim_text="Costs too high",
                evidence="e", status="defeated", attack_text="No data supports this"
            ),
        ]
        result = AdversarialRoundResult(claims=claims)
        transcript = result.to_transcript()
        assert "ADVERSARIAL DEBATE RESULTS" in transcript
        assert "50%" in transcript
        assert "SURVIVING CLAIMS" in transcript
        assert "DEFEATED CLAIMS" in transcript
        assert "Innovator" in transcript
        assert "Skeptic" in transcript


class TestRunAdversarialDebate:
    @pytest.mark.asyncio
    async def test_full_pipeline(self):
        agents = _make_agents(3)
        decisions_r1 = _make_decisions_r1(agents)
        adversary_map = _make_adversary_map(agents, decisions_r1)
        semaphore = asyncio.Semaphore(5)

        events = []

        decisions_r2, adversarial_result = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test stimulus for adversarial debate",
            adversary_map=adversary_map,
            semaphore=semaphore,
            depth="standard",
            headless=True,
            progress_callback=lambda msg: None,
            event_callback=lambda e: events.append(e),
        )

        # Verify structure
        assert len(decisions_r2) == 3
        assert isinstance(adversarial_result, AdversarialRoundResult)
        assert len(adversarial_result.claims) > 0

        # Verify decisions have required fields
        for d in decisions_r2:
            assert "id" in d
            assert "archetype" in d
            assert "action" in d
            assert "utility" in d
            assert "statement" in d

        # Verify events were emitted
        event_types = [e["type"] for e in events]
        assert "adversarial_claims" in event_types
        assert "adversarial_result" in event_types

    @pytest.mark.asyncio
    async def test_utility_penalized_on_defeat(self):
        agents = _make_agents(2)
        decisions_r1 = _make_decisions_r1(agents)
        adversary_map = _make_adversary_map(agents, decisions_r1)
        semaphore = asyncio.Semaphore(5)

        decisions_r2, result = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test",
            adversary_map=adversary_map,
            semaphore=semaphore,
            depth="standard",
            headless=True,
            progress_callback=None,
            event_callback=None,
        )

        # If any claims are defeated, utility should be lower than original
        for i, d in enumerate(decisions_r2):
            original_utility = decisions_r1[i]["utility"]
            # Utility should be <= original (survival_factor <= 1)
            assert d["utility"] <= original_utility + 0.001  # floating point tolerance

    @pytest.mark.asyncio
    async def test_survival_rate_in_range(self):
        agents = _make_agents(4)
        decisions_r1 = _make_decisions_r1(agents)
        adversary_map = _make_adversary_map(agents, decisions_r1)
        semaphore = asyncio.Semaphore(5)

        _, result = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test scenario",
            adversary_map=adversary_map,
            semaphore=semaphore,
            depth="standard",
            headless=True,
            progress_callback=None,
            event_callback=None,
        )

        assert 0.0 <= result.survival_rate <= 1.0

    @pytest.mark.asyncio
    async def test_negative_utility_dampened_at_most_half_and_empty_claims_unchanged(self):
        agents = _make_agents(2)
        agents[0].extract_claims = AsyncMock(return_value=[{"claim": "Fatal flaw", "evidence": "e"}])
        agents[0].attack_claims = AsyncMock(return_value=[])
        agents[0].defend_claims = AsyncMock(return_value=[{"response": "concede", "argument": "You are right"}])
        agents[1].extract_claims = AsyncMock(return_value=[])
        agents[1].attack_claims = AsyncMock(return_value=[{"flaw": "bad", "counter_evidence": "x", "severity": "fatal"}])
        decisions_r1 = _make_decisions_r1(agents)
        decisions_r1[0]["utility"] = -0.6
        decisions_r1[1]["utility"] = -0.4
        decisions_r2, _ = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test",
            adversary_map=_make_adversary_map(agents, decisions_r1),
            semaphore=asyncio.Semaphore(2),
            headless=True,
        )
        assert decisions_r2[0]["utility"] == pytest.approx(-0.3)
        assert decisions_r2[1]["utility"] == pytest.approx(-0.4)

    @pytest.mark.asyncio
    async def test_defend_claims_batched_once_per_agent(self):
        agents = _make_agents(2)
        spy_0 = AsyncMock(wraps=agents[0].defend_claims)
        spy_1 = AsyncMock(wraps=agents[1].defend_claims)
        agents[0].defend_claims = spy_0
        agents[1].defend_claims = spy_1
        decisions_r1 = _make_decisions_r1(agents)
        await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test",
            adversary_map=_make_adversary_map(agents, decisions_r1),
            semaphore=asyncio.Semaphore(2),
            headless=True,
        )
        assert spy_0.await_count == 1
        assert spy_1.await_count == 1
        assert len(spy_0.await_args.args[0]) == 2

    @pytest.mark.asyncio
    async def test_fatal_rebut_requires_new_evidence(self):
        agents = _make_agents(2)
        agents[0].extract_claims = AsyncMock(return_value=[
            {"claim": "Claim A", "evidence": "e"},
            {"claim": "Claim B", "evidence": "e"},
        ])
        agents[0].attack_claims = AsyncMock(return_value=[])
        agents[0].defend_claims = AsyncMock(return_value=[
            {"response": "rebut", "argument": "Still disagree strongly", "new_evidence": "", "amended_claim": ""},
            {"response": "rebut", "argument": "Refuted by audit", "new_evidence": "Signed OJK memo #12 dated 2026", "amended_claim": ""},
        ])
        agents[1].extract_claims = AsyncMock(return_value=[])
        agents[1].attack_claims = AsyncMock(return_value=[
            {"flaw": "fatal 1", "counter_evidence": "x", "severity": "fatal"},
            {"flaw": "fatal 2", "counter_evidence": "y", "severity": "fatal"},
        ])
        decisions_r1 = _make_decisions_r1(agents)
        _, result = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test",
            adversary_map=_make_adversary_map(agents, decisions_r1),
            semaphore=asyncio.Semaphore(2),
            headless=True,
        )
        assert result.claims[0].status == "defeated"
        assert result.claims[1].status == "standing"

    @pytest.mark.asyncio
    async def test_amend_without_material_change_is_defeated(self):
        agents = _make_agents(2)
        agents[0].extract_claims = AsyncMock(return_value=[
            {"claim": "Claim A", "evidence": "e"},
            {"claim": "Claim B", "evidence": "e"},
        ])
        agents[0].attack_claims = AsyncMock(return_value=[])
        agents[0].defend_claims = AsyncMock(return_value=[
            {"response": "amend", "argument": "Tweaked wording", "new_evidence": "", "amended_claim": ""},
            {"response": "amend", "argument": "Same claim", "new_evidence": "", "amended_claim": "claim b"},
        ])
        agents[1].extract_claims = AsyncMock(return_value=[])
        agents[1].attack_claims = AsyncMock(return_value=[
            {"flaw": "gap 1", "counter_evidence": "x", "severity": "serious"},
            {"flaw": "gap 2", "counter_evidence": "y", "severity": "serious"},
        ])
        decisions_r1 = _make_decisions_r1(agents)
        _, result = await run_adversarial_debate(
            agents=agents,
            decisions_r1=decisions_r1,
            stimulus="Test",
            adversary_map=_make_adversary_map(agents, decisions_r1),
            semaphore=asyncio.Semaphore(2),
            headless=True,
        )
        assert result.claims[0].status == "defeated"
        assert result.claims[1].status == "defeated"


class TestSimulationRequestModel:
    def test_mode_field_default(self):
        from src.api.models import SimulationRequest
        req = SimulationRequest(stimulus="test scenario")
        assert req.mode == "collaborative"

    def test_mode_field_adversarial(self):
        from src.api.models import SimulationRequest
        req = SimulationRequest(stimulus="test scenario", mode="adversarial")
        assert req.mode == "adversarial"

    def test_mode_field_invalid(self):
        from src.api.models import SimulationRequest
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            SimulationRequest(stimulus="test", mode="invalid")
