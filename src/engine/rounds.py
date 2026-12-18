"""Round execution, decision extraction, and profile-building helpers."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Optional

from src.agent.agent import Agent
from src.agent.swarm import generate_llm_swarm
from src.llm.client import OllamaClient
from src.schema.simulation_schema import SimulationSchema

if TYPE_CHECKING:
    from src.agent.profile import AgentProfile


async def run_perception(
    idx: int,
    agent: Agent,
    stimulus: str,
    statuses: list[dict],
    semaphore: asyncio.Semaphore,
    depth: str = "standard",
) -> None:
    await asyncio.sleep(idx * 0.3)  # Minimal stagger to avoid burst
    await execute_round(
        idx,
        statuses,
        semaphore,
        in_progress_label="Thinking...",
        coroutine_factory=lambda: agent.perceive_and_react(stimulus, depth=depth),
    )


async def run_debate(
    idx: int,
    agent: Agent,
    stimulus: str,
    round1_transcript: str,
    adversary: Optional[dict | list[dict]],
    statuses: list[dict],
    semaphore: asyncio.Semaphore,
    depth: str = "standard",
    faction_context: Optional[str] = None,
) -> None:
    await asyncio.sleep(idx * 0.5)  # Minimal stagger to avoid burst
    await execute_round(
        idx,
        statuses,
        semaphore,
        in_progress_label="Debating...",
        coroutine_factory=lambda: agent.debate_and_react(
            stimulus, round1_transcript,
            adversary=adversary if adversary else None,
            depth=depth,
            faction_context=faction_context,
        ),
    )


async def run_crisis(
    idx: int,
    agent: Agent,
    crisis: str,
    original_stimulus: str,
    statuses: list[dict],
    semaphore: asyncio.Semaphore,
    depth: str = "standard",
) -> None:
    await asyncio.sleep(idx * 0.5)  # Minimal stagger to avoid burst
    await execute_round(
        idx,
        statuses,
        semaphore,
        in_progress_label="Reacting...",
        coroutine_factory=lambda: agent.react_to_crisis(crisis, original_stimulus, depth=depth),
    )


async def run_reconciliation(
    idx: int,
    agent: Agent,
    stimulus: str,
    full_transcript: str,
    statuses: list[dict],
    semaphore: asyncio.Semaphore,
    depth: str = "standard",
) -> None:
    await asyncio.sleep(idx * 0.3)  # Minimal stagger to avoid burst
    await execute_round(
        idx,
        statuses,
        semaphore,
        in_progress_label="Reconciling...",
        coroutine_factory=lambda: agent.reconcile(stimulus, full_transcript, depth=depth),
    )


async def execute_round(
    idx: int,
    statuses: list[dict],
    semaphore: asyncio.Semaphore,
    in_progress_label: str,
    coroutine_factory,
) -> None:
    start = time.time()
    statuses[idx]["status"] = in_progress_label
    try:
        async with semaphore:
            result = await coroutine_factory()
        # Write result BEFORE status so extract_decision never sees empty result for "Completed"
        statuses[idx]["result"] = result
        statuses[idx]["duration"] = time.time() - start
        statuses[idx]["status"] = "Failed" if "error" in result else "Completed"
    except Exception as e:
        statuses[idx]["result"] = {"error": str(e)}
        statuses[idx]["duration"] = time.time() - start
        statuses[idx]["status"] = "Failed"


def make_statuses(agents: list[Agent]) -> list[dict]:
    return [
        {
            "id": a.profile.agent_id,
            "archetype": a.profile.archetype,
            "status": "Pending...",
            "duration": 0.0,
            "result": {},
        }
        for a in agents
    ]


def extract_decision(agent: Agent, status_entry: dict, schema: SimulationSchema) -> dict:
    archetype_title = agent.profile.archetype.replace("_", " ")
    result = status_entry["result"]
    fallback_action = schema.actions[0].name if schema.actions else "ABSTAIN"

    if "error" in result or not result:
        return {
            "id": agent.profile.agent_id,
            "archetype": archetype_title,
            "action": fallback_action,
            "utility": 0.0,
            "utility_dimensions": {},
            "reasoning_chain": [],
            "monologue": f"Error: {result.get('error', 'no response')}",
            "statement": "(no response)",
            "new_state": agent.profile.current_internal_state,
            "duration": status_entry["duration"],
        }
    return {
        "id": agent.profile.agent_id,
        "archetype": archetype_title,
        "action": result.get("action_decision", fallback_action),
        "utility": result.get("utility", 0.0),
        "utility_dimensions": result.get("utility_dimensions", {}),
        "reasoning_chain": result.get("reasoning_chain", []),
        "monologue": result.get("internal_reflection", "..."),
        "statement": result.get("public_statement", "..."),
        "new_state": result.get("new_internal_state", agent.profile.current_internal_state),
        "duration": status_entry["duration"],
    }


def detect_language(text: str) -> str | None:
    """Detect if stimulus is written in a non-English language. Returns language name or None."""
    # Simple heuristic: check for common Indonesian/Malay markers
    indo_markers = {"dan", "yang", "untuk", "dengan", "dari", "ini", "itu", "akan",
                    "pada", "tidak", "atau", "juga", "sudah", "bisa", "ada", "ke",
                    "di", "agar", "serta", "oleh", "karena", "jika", "bahwa"}
    words = set(text.lower().split())
    indo_hits = words & indo_markers
    if len(indo_hits) >= 3 or (len(indo_hits) >= 2 and len(words) < 20):
        return "Indonesian"
    return None


def apply_schema_overrides(schema: SimulationSchema, overrides: dict) -> SimulationSchema:
    """Apply user overrides to the generated schema, returning a new schema.

    Supported overrides:
        actions: list of {name, description, is_terminal} — replaces action list
        evaluation_dimensions: list of dimension names
        state_vocabulary: list of state names
    """
    data = schema.to_dict()

    if "actions" in overrides:
        data["actions"] = [
            {
                "name": str(a.get("name", "")).upper().strip(),
                "description": str(a.get("description", "")),
                "is_terminal": bool(a.get("is_terminal", False)),
                "affects_resource": a.get("affects_resource"),
            }
            for a in overrides["actions"]
            if a.get("name")
        ]

    if "evaluation_dimensions" in overrides:
        data["evaluation_dimensions"] = [str(d) for d in overrides["evaluation_dimensions"] if d]

    if "state_vocabulary" in overrides:
        data["state_vocabulary"] = [str(s) for s in overrides["state_vocabulary"] if s]

    return SimulationSchema.from_dict(data)


async def build_all_profiles(
    client: OllamaClient,
    schema: SimulationSchema,
    stimulus: str,
    agent_count: int,
    custom_stakeholders: Optional[list[dict]] = None,
    rag_perspectives: Optional[dict[str, list[str]]] = None,
) -> list["AgentProfile"]:
    """Build agent profiles: custom stakeholders first, then fill remaining with LLM swarm."""
    from src.agent.custom_profile import build_custom_profiles

    custom_profiles = []
    exclude_roles = []

    if custom_stakeholders:
        custom_profiles = await build_custom_profiles(
            custom_stakeholders, schema, stimulus, client, start_index=0
        )
        exclude_roles = [s["role"] for s in custom_stakeholders]

    # Fill remaining slots with LLM-generated swarm
    remaining_count = max(0, agent_count - len(custom_profiles))
    generated_profiles = []
    if remaining_count > 0:
        generated_profiles = await generate_llm_swarm(
            client, schema, stimulus, remaining_count,
            rag_perspectives=rag_perspectives,
            exclude_roles=exclude_roles if exclude_roles else None,
        )
        # Re-number generated agents to follow custom ones
        for i, p in enumerate(generated_profiles):
            p.agent_id = f"SIM-AGT-{len(custom_profiles) + i + 1:03d}"

    return custom_profiles + generated_profiles
