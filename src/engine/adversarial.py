"""Adversarial debate round orchestration (R2a -> R2b -> R2c)."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from src.agent.adversary import AdversarialRoundResult, ArgumentClaim
from src.agent.agent import Agent


def _is_pseudo_concession(defense_text: str) -> bool:
    """Detect when a defense acknowledges the attack is correct but still tries to amend.

    Only triggers on STRONG concession signals — where the defender explicitly
    states they cannot defend the claim, not just that the attack has partial merit.
    Partial acknowledgment + new evidence is legitimate amendment.
    """
    if not defense_text:
        return False
    lower = defense_text.lower()[:250]  # Check first 250 chars

    # Strong concession: explicitly saying "I cannot/won't defend"
    strong_concession_phrases = [
        "i cannot defend",
        "i can't defend",
        "cannot be defended",
        "i cannot rebut",
        "i can't rebut",
        "i will not defend",
        "i won't defend",
        "indefensible",
    ]
    if any(phrase in lower for phrase in strong_concession_phrases):
        return True

    # Weaker signal: "attack is correct" — only counts if no new evidence follows
    weak_concession_phrases = [
        "the attack is correct",
        "the attack is substantially correct",
        "the attack is largely correct",
    ]
    if any(phrase in lower for phrase in weak_concession_phrases):
        # Check if there's new evidence introduced after the concession
        new_evidence_signals = [
            "however", "but", "nevertheless", "that said",
            "new evidence", "additional data", "what the attack misses",
            "the attacker overlooks", "counter-evidence",
        ]
        # If no new evidence signal found, it's a pseudo-concession
        rest_of_text = defense_text.lower()[50:]  # Skip the opening concession
        if not any(signal in rest_of_text for signal in new_evidence_signals):
            return True

    return False


async def _throttled_extract(
    agent: Agent,
    stimulus: str,
    r1_decision: dict,
    semaphore: asyncio.Semaphore,
    idx: int,
) -> list[dict]:
    await asyncio.sleep(idx * 0.2)
    async with semaphore:
        return await agent.extract_claims(stimulus, r1_decision)


async def _throttled_attack(
    agent: Agent,
    target_claims: list[dict],
    target_archetype: str,
    stimulus: str,
    semaphore: asyncio.Semaphore,
    idx: int,
) -> list[dict]:
    await asyncio.sleep(idx * 0.3)
    async with semaphore:
        return await agent.attack_claims(target_claims, target_archetype, stimulus)


async def _throttled_defend(
    agent: Agent,
    claim: str,
    attack_text: str,
    severity: str,
    semaphore: asyncio.Semaphore,
) -> dict:
    async with semaphore:
        return await agent.defend_claim(claim, attack_text, severity)


async def run_adversarial_debate(
    agents: list[Agent],
    decisions_r1: list[dict],
    stimulus: str,
    adversary_map: dict[str, Any],
    semaphore: asyncio.Semaphore,
    depth: str = "standard",
    headless: bool = False,
    progress_callback: Optional[Any] = None,
    event_callback: Optional[Any] = None,
) -> tuple[list[dict], AdversarialRoundResult]:
    """Orchestrate the 3-phase adversarial debate (R2a -> R2b -> R2c).

    Returns:
        (decisions_r2, adversarial_result) — decisions_r2 in same format as
        collaborative mode for downstream compatibility.
    """
    def _progress(msg: str):
        if progress_callback:
            progress_callback(msg)

    def _emit(event: dict):
        if event_callback:
            event_callback(event)

    all_claims: list[ArgumentClaim] = []

    # --- R2a: Claim Extraction (parallel) ---
    _progress("R2a: Extracting claims...")
    if headless:
        _emit({"type": "stage", "stage": "adversarial_r2a", "progress": 40})

    extract_tasks = []
    for i, agent in enumerate(agents):
        extract_tasks.append(
            asyncio.create_task(
                _throttled_extract(agent, stimulus, decisions_r1[i], semaphore, i)
            )
        )
    extracted_claims_per_agent = await asyncio.gather(*extract_tasks)

    # Build claim objects and index by agent_id
    claims_by_agent: dict[str, list[ArgumentClaim]] = {}
    for i, agent in enumerate(agents):
        agent_claims = []
        for c in extracted_claims_per_agent[i]:
            claim_obj = ArgumentClaim(
                agent_id=agent.profile.agent_id,
                archetype=agent.profile.archetype.replace("_", " "),
                claim_text=c.get("claim", ""),
                evidence=c.get("evidence", ""),
            )
            agent_claims.append(claim_obj)
            all_claims.append(claim_obj)
        claims_by_agent[agent.profile.agent_id] = agent_claims

    if headless:
        _emit({
            "type": "adversarial_claims",
            "total": len(all_claims),
            "per_agent": {a.profile.agent_id: len(claims_by_agent.get(a.profile.agent_id, [])) for a in agents},
        })

    # --- R2b: Attack (parallel — each agent attacks their adversary's claims) ---
    _progress("R2b: Adversarial attacks...")
    if headless:
        _emit({"type": "stage", "stage": "adversarial_r2b", "progress": 55})

    attack_tasks = []
    attack_assignments: list[tuple[int, str]] = []  # (attacker_idx, target_agent_id)

    for i, agent in enumerate(agents):
        target_decision = adversary_map.get(agent.profile.agent_id)
        if target_decision is None:
            continue
        target_id = target_decision["id"]
        target_claims_raw = claims_by_agent.get(target_id, [])
        if not target_claims_raw:
            continue
        target_archetype = target_decision.get("archetype", "opponent")
        claims_for_attack = [{"claim": c.claim_text, "evidence": c.evidence} for c in target_claims_raw]

        attack_tasks.append(
            asyncio.create_task(
                _throttled_attack(agent, claims_for_attack, target_archetype, stimulus, semaphore, i)
            )
        )
        attack_assignments.append((i, target_id))

    attack_results = await asyncio.gather(*attack_tasks)

    # Map attacks back to claims
    for task_idx, (attacker_idx, target_id) in enumerate(attack_assignments):
        attacks = attack_results[task_idx]
        target_claims = claims_by_agent.get(target_id, [])
        for j, claim_obj in enumerate(target_claims):
            if j < len(attacks):
                attack = attacks[j]
                claim_obj.attack_text = attack.get("flaw", "") + " " + attack.get("counter_evidence", "")
                claim_obj.attack_severity = attack.get("severity", "serious")

    # --- R2c: Defend (parallel — each agent defends their attacked claims) ---
    _progress("R2c: Defending claims...")
    if headless:
        _emit({"type": "stage", "stage": "adversarial_r2c", "progress": 70})

    defend_tasks = []
    defend_claim_refs: list[ArgumentClaim] = []

    for i, agent in enumerate(agents):
        for claim_obj in claims_by_agent.get(agent.profile.agent_id, []):
            if not claim_obj.attack_text:
                # Not attacked — survives by default
                continue
            defend_tasks.append(
                asyncio.create_task(
                    _throttled_defend(agent, claim_obj.claim_text, claim_obj.attack_text, claim_obj.attack_severity, semaphore)
                )
            )
            defend_claim_refs.append(claim_obj)

    defend_results = await asyncio.gather(*defend_tasks)

    # Apply defense results to claims
    for idx, claim_obj in enumerate(defend_claim_refs):
        defense = defend_results[idx]
        response_type = defense.get("response", "concede").lower()
        claim_obj.defense_response = response_type
        claim_obj.defense_text = defense.get("argument", "")
        claim_obj.amended_claim = defense.get("amended_claim", "")

        # Determine survival with severity-based ruling:
        # - "fatal" attack + "amend" defense = defeated (amendment can't fix broken logic)
        # - "fatal" attack + defense acknowledges flaw = defeated
        # - "serious" attack + "amend" with concession language = defeated
        if response_type == "concede":
            claim_obj.status = "defeated"
        elif response_type == "amend":
            # Severity gate: fatal attacks cannot be amended away
            if claim_obj.attack_severity == "fatal":
                claim_obj.status = "defeated"
            # Detect pseudo-concessions disguised as amendments
            elif _is_pseudo_concession(claim_obj.defense_text):
                claim_obj.status = "defeated"
            else:
                claim_obj.status = "amended"
        else:  # "rebut"
            # Even rebuttals against fatal attacks need new evidence
            if claim_obj.attack_severity == "fatal" and _is_pseudo_concession(claim_obj.defense_text):
                claim_obj.status = "defeated"
            else:
                claim_obj.status = "standing"

    adversarial_result = AdversarialRoundResult(claims=all_claims)

    if headless:
        _emit({
            "type": "adversarial_result",
            "survival_rate": adversarial_result.survival_rate,
            "total_claims": len(all_claims),
            "survived": len(adversarial_result.surviving_claims),
            "defeated": len(adversarial_result.defeated_claims),
        })

    # --- Build decisions_r2 in standard format for downstream compatibility ---
    decisions_r2: list[dict] = []
    for i, agent in enumerate(agents):
        agent_claims = claims_by_agent.get(agent.profile.agent_id, [])
        surviving = [c for c in agent_claims if c.survived]

        # Utility adjusted: penalize agents whose claims got destroyed
        original_utility = decisions_r1[i].get("utility", 0.0)
        if agent_claims:
            survival_factor = len(surviving) / len(agent_claims)
        else:
            survival_factor = 0.5
        adjusted_utility = original_utility * survival_factor

        # Statement synthesized from surviving claims
        if surviving:
            statement_parts = [c.amended_claim if c.amended_claim else c.claim_text for c in surviving]
            statement = "Claims that survived challenge: " + "; ".join(statement_parts)
        else:
            statement = "All claims were defeated in adversarial debate."

        decisions_r2.append({
            "id": agent.profile.agent_id,
            "archetype": agent.profile.archetype.replace("_", " "),
            "action": decisions_r1[i].get("action", "ABSTAIN"),
            "utility": adjusted_utility,
            "utility_dimensions": decisions_r1[i].get("utility_dimensions", {}),
            "reasoning_chain": decisions_r1[i].get("reasoning_chain", []),
            "monologue": f"Adversarial debate: {len(surviving)}/{len(agent_claims)} claims survived.",
            "statement": statement,
            "new_state": agent.profile.current_internal_state,
            "duration": 0.0,
        })

    return decisions_r2, adversarial_result
