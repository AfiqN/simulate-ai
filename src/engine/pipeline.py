"""Core headless-capable simulation pipeline orchestration."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from typing import Any, Optional

from config import MAX_CONCURRENCY
from src.agent.adversary import (
    AdversarialRoundResult,
    compute_adversary_map,
    compute_panel_challenges,
    evolve_adversary_map,
    evolve_adversary_map_v2,
)
from src.agent.agent import Agent
from src.agent.factions import FactionTracker
from src.dynamics.conditional import ConditionalEngine, default_rules
from src.engine.adversarial import run_adversarial_debate
from src.engine.rounds import (
    apply_schema_overrides,
    build_all_profiles,
    detect_language,
    extract_decision,
    make_statuses,
    run_crisis,
    run_debate,
    run_perception,
    run_reconciliation,
)
from src.llm.client import OllamaClient
from src.report.compiler import ExecutiveCompiler, compute_resilience_metrics
from src.report.metrics import compute_quantitative_metrics
from src.report.sensitivity import compute_sensitivity_analysis
from src.schema.architect import design_schema


async def run_simulation_pipeline(
    client: OllamaClient,
    stimulus: str,
    agent_count: int,
    concurrency: int,
    crisis_override: Optional[str] = None,
    headless: bool = False,
    rag_enabled: Optional[bool] = None,
    progress_callback: Optional[Any] = None,
    event_callback: Optional[Any] = None,
    depth: str = "standard",
    mode: str = "collaborative",
    schema_approval_callback: Optional[Any] = None,
    custom_stakeholders: Optional[list[dict]] = None,
    historical_precedents: Optional[list[dict]] = None,
) -> dict[str, Any]:
    concurrency = max(1, min(concurrency, MAX_CONCURRENCY))

    # Lazy-import Rich/CLI helpers only for interactive terminal runs.
    if not headless:
        from rich.live import Live
        from rich.panel import Panel
        from rich.rule import Rule
        from rich.spinner import Spinner

        from src.cli import console
        from src.cli.rendering import (
            drive_live_table,
            render_agent_table,
            render_final_summary,
            render_round_panel,
            render_schema_panel,
        )

    def _progress(msg: str):
        if progress_callback:
            progress_callback(msg)

    def _emit(event: dict):
        if event_callback:
            event_callback(event)

    # --- RAG Setup ---
    from src.rag.client import WebSearchClient
    from src.rag.query_gen import generate_perspective_queries, generate_crisis_query
    from src.rag.processor import extract_facts_with_llm
    from src.rag.models import RAGMetadata

    rag_client = None
    rag_metadata = RAGMetadata()
    if rag_enabled is not False:
        rag_client = WebSearchClient.create_if_available()
    # The outer API/CLI owner closes this even when the pipeline raises.
    setattr(client, "_simulation_rag_client", rag_client)

    # Detect stimulus language for report output
    stimulus_language = detect_language(stimulus)

    if not headless:
        with Live(
            Spinner("aesthetic", text="[bold yellow]Architect is designing the simulation schema...[/bold yellow]"),
            refresh_per_second=10,
        ) as live:
            _progress("Designing simulation schema...")
            schema = await design_schema(client, stimulus)
            live.update("[bold green]✔ Schema designed.[/bold green]")
    else:
        _progress("Designing simulation schema...")
        _emit({"type": "stage", "stage": "schema", "progress": 0})
        schema = await design_schema(client, stimulus)

    # --- RAG: Post-Architect, Per-Role Perspectives ---
    swarm_rag_perspectives = None
    if rag_client:
        _progress("RAG: searching perspectives per role...")
        perspective_queries = await generate_perspective_queries(client, schema)
        all_perspectives: dict[str, list[str]] = {}
        all_query_strings: list[str] = []
        for cluster_id, queries in perspective_queries.items():
            cluster_facts: list[str] = []
            for qi, query in enumerate(queries):
                all_query_strings.append(query)
                # First query (index 0) is sentiment — allow social platforms
                is_sentiment = (qi == 0)
                results = await rag_client.search(query, allow_social=is_sentiment)
                if results:
                    processed = await extract_facts_with_llm(
                        client, results, query,
                        context=f"Scenario: {schema.scenario_name}. Role: {cluster_id}",
                        max_facts=4,
                    )
                    if processed.facts:
                        cluster_facts.extend(processed.facts)
                # Small delay between queries to avoid SearXNG engine rate limits
                await asyncio.sleep(1.5)
            if cluster_facts:
                all_perspectives[cluster_id] = cluster_facts
        if all_perspectives:
            swarm_rag_perspectives = all_perspectives
            rag_metadata.record("post_architect_perspectives", all_query_strings, processed)

    if headless:
        _emit({"type": "schema_ready", "data": {"scenario_name": schema.scenario_name, "evaluation_dimensions": schema.evaluation_dimensions, "actions": [{"name": a.name, "is_terminal": a.is_terminal} for a in schema.actions]}})

    # --- Schema Approval Gate ---
    if schema_approval_callback:
        schema_overrides = await schema_approval_callback(schema)
        if schema_overrides:
            schema = apply_schema_overrides(schema, schema_overrides)

    # --- Historical Context ---
    from src.dynamics.historical import build_historical_context, HistoricalContext
    historical_context: Optional[HistoricalContext] = None
    if historical_precedents or rag_client:
        _progress("Building historical context...")
        historical_context = await build_historical_context(
            client,
            scenario_name=schema.scenario_name,
            stimulus=stimulus,
            dimensions=schema.evaluation_dimensions,
            rag_client=rag_client if rag_enabled is not False else None,
            user_precedents=historical_precedents,
        )
        if historical_context.precedents and headless:
            _emit({"type": "historical_context", "precedents": [
                {"title": p.title, "year": p.year, "summary": p.summary, "outcome": p.outcome, "relevance": p.relevance, "domain": p.domain, "source": p.source}
                for p in historical_context.precedents
            ]})

    # Prepare historical prompt section for agents
    historical_prompt_section = ""
    if historical_context and historical_context.precedents:
        historical_prompt_section = historical_context.to_agent_prompt_section(max_precedents=3)

    if not headless:
        render_schema_panel(schema)

        console.print()
        with Live(
            Spinner("aesthetic", text="[bold yellow]Generating agent personas...[/bold yellow]"),
            refresh_per_second=10,
        ) as live:
            _progress(f"Generating {agent_count} agent personas...")
            profiles = await build_all_profiles(
                client, schema, stimulus, agent_count,
                custom_stakeholders=custom_stakeholders,
                rag_perspectives=swarm_rag_perspectives,
            )
            live.update("[bold green]✔ Personas generated.[/bold green]")
    else:
        _progress(f"Generating {agent_count} agent personas...")
        _emit({"type": "stage", "stage": "swarm", "progress": 16})
        profiles = await build_all_profiles(
            client, schema, stimulus, agent_count,
            custom_stakeholders=custom_stakeholders,
            rag_perspectives=swarm_rag_perspectives,
        )

    agents = [Agent(profile, client, schema) for profile in profiles]

    # Inject historical context into all agents
    if historical_prompt_section:
        for agent in agents:
            agent.historical_context = historical_prompt_section

    if headless:
        _emit({"type": "swarm_ready", "agents": [{"id": p.agent_id, "archetype": p.archetype, "cluster_id": p.linguistic_cluster_id, "influence_weight": p.influence_weight, "backstory": p.backstory} for p in profiles]})
    if not headless:
        render_agent_table(profiles, schema)

    semaphore = asyncio.Semaphore(concurrency)

    # --- Round 1 ---
    _progress("Round 1: agents perceiving stimulus...")
    if headless:
        _emit({"type": "stage", "stage": "round1", "progress": 33})
    if not headless:
        console.print()
        console.print(Rule("[bold cyan]ROUND 1 — INITIAL PERCEPTION[/bold cyan]"))
    statuses_r1 = make_statuses(agents)
    t0 = time.time()
    tasks_r1 = [
        asyncio.create_task(run_perception(i, a, stimulus, statuses_r1, semaphore, depth=depth))
        for i, a in enumerate(agents)
    ]
    if not headless:
        await drive_live_table(statuses_r1, "Round 1 Monitor", {"Thinking..."})
    await asyncio.gather(*tasks_r1)
    dur_r1 = time.time() - t0

    decisions_r1: list[dict] = []
    transcript_parts_r1: list[str] = []
    for i, a in enumerate(agents):
        d = extract_decision(a, statuses_r1[i], schema)
        decisions_r1.append(d)
        if headless:
            _emit({"type": "agent_done", "round": 1, "data": d})
        if not headless:
            render_round_panel("Round 1 — Initial Perception", d, schema, statuses_r1[i]["duration"])
        transcript_parts_r1.append(
            f"Agent: {d['archetype']} (ID: {d['id']})\n"
            f"- Public Statement: \"{d['statement']}\"\n"
            f"- Action Committed: {d['action']}"
        )
    full_round1_transcript = "\n\n".join(transcript_parts_r1)

    if headless:
        _emit({"type": "round_summary", "round": 1, "data": {"decisions": decisions_r1, "vote_tally": dict(Counter(d["action"] for d in decisions_r1 if "error" not in d))}})

    # Initialize faction tracker and record Round 1
    faction_tracker: Optional[FactionTracker] = None
    conditional_engine = ConditionalEngine(default_rules())
    if depth != "quick":
        faction_tracker = FactionTracker()
        faction_tracker.record_round(1, decisions_r1)
        if headless:
            latest = faction_tracker.get_latest()
            if latest:
                _emit({"type": "faction_update", "round": 1, "data": {a: {"size": f.size, "cohesion": f.cohesion} for a, f in latest.factions.items()}})

    # Evaluate conditional triggers after Round 1
    r1_triggers = conditional_engine.evaluate(
        round_num=1,
        decisions=decisions_r1,
        prev_decisions=None,
        faction_data=(faction_tracker.get_latest().factions if faction_tracker and faction_tracker.get_latest() else None),
    )
    if r1_triggers and headless:
        _emit({"type": "triggers_fired", "round": 1, "triggers": [{"rule": t.rule_name, "effect": t.effect, "context": t.context} for t in r1_triggers]})

    adversary_map = compute_adversary_map(decisions_r1, agents)
    if not headless:
        console.print()
        console.print(
            Panel(
                "\n".join(
                    f"[bold yellow]{decisions_r1[i]['archetype']}[/bold yellow] → challenges → "
                    f"[bold red]"
                    f"{adversary_map[decisions_r1[i]['id']]['archetype'] if adversary_map[decisions_r1[i]['id']] else 'no adversary (homogeneous swarm)'}"
                    f"[/bold red]"
                    for i in range(len(agents))
                ),
                title="[bold cyan]Directed Interaction Graph (ΔU Pairing)[/bold cyan]",
                border_style="cyan",
            )
        )

    # --- Round 2 (skipped in quick mode) ---
    dur_r2 = 0.0
    decisions_r2: list[dict] = []
    full_round2_transcript = full_round1_transcript  # fallback for quick mode
    adversarial_result: Optional[AdversarialRoundResult] = None

    if depth != "quick":
        if mode == "adversarial":
            # --- Adversarial Mode: Attack/Defend Debate ---
            if not headless:
                console.print()
                console.print(Rule("[bold red]ROUND 2 — ADVERSARIAL DEBATE[/bold red]"))
            _progress("Round 2: adversarial debate (extract → attack → defend)...")
            if headless:
                _emit({"type": "stage", "stage": "round2_adversarial", "progress": 50})

            t0 = time.time()
            decisions_r2, adversarial_result = await run_adversarial_debate(
                agents=agents,
                decisions_r1=decisions_r1,
                stimulus=stimulus,
                adversary_map=adversary_map,
                semaphore=semaphore,
                depth=depth,
                headless=headless,
                progress_callback=progress_callback,
                event_callback=event_callback,
            )
            dur_r2 = time.time() - t0

            if not headless:
                # Render adversarial summary panel
                survived = len(adversarial_result.surviving_claims)
                total = len(adversarial_result.claims)
                console.print()
                console.print(
                    Panel(
                        f"[bold green]{survived}[/bold green]/{total} claims survived adversarial challenge "
                        f"([bold]{adversarial_result.survival_rate:.0%}[/bold] survival rate)\n\n"
                        + "\n".join(
                            f"[red]✗[/red] {d}" for d in adversarial_result.key_defeats[:5]
                        ) if adversarial_result.key_defeats else f"All {total} claims survived.",
                        title="[bold red]Adversarial Debate Results[/bold red]",
                        border_style="red",
                    )
                )

            if headless:
                _emit({"type": "round_summary", "round": 2, "data": {"mode": "adversarial", "decisions": decisions_r2, "survival_rate": adversarial_result.survival_rate}})

            transcript_parts_r2 = [
                f"Agent: {d['archetype']} (ID: {d['id']})\n"
                f"- Public Statement: \"{d['statement']}\"\n"
                f"- Action: {d['action']}"
                for d in decisions_r2
            ]
            full_round2_transcript = "\n\n".join(transcript_parts_r2)

            # Evolve adversary map (use basic evolution since faction dynamics differ in adversarial)
            adversary_map = evolve_adversary_map(adversary_map, decisions_r1, decisions_r2, agents)

            # Evaluate conditional triggers after Round 2
            r2_triggers = conditional_engine.evaluate(
                round_num=2,
                decisions=decisions_r2,
                prev_decisions=decisions_r1,
                faction_data=(faction_tracker.get_latest().factions if faction_tracker and faction_tracker.get_latest() else None),
            )
            if r2_triggers and headless:
                _emit({"type": "triggers_fired", "round": 2, "triggers": [{"rule": t.rule_name, "effect": t.effect, "context": t.context} for t in r2_triggers]})

        else:
            # --- Collaborative Mode (existing behavior) ---
            _progress("Round 2: directed debate...")
            if headless:
                _emit({"type": "stage", "stage": "round2", "progress": 50})
            if not headless:
                console.print()
                console.print(Rule("[bold magenta]ROUND 2 — DIRECTED DEBATE[/bold magenta]"))

            # Compute panel challenges for deep mode
            panel_map: Optional[dict] = None
            if depth == "deep" and faction_tracker:
                panel_map = compute_panel_challenges(faction_tracker, decisions_r1, agents)

            statuses_r2 = make_statuses(agents)
            t0 = time.time()
            tasks_r2 = [
                asyncio.create_task(run_debate(
                    i, a, stimulus, full_round1_transcript,
                    adversary=(panel_map.get(a.profile.agent_id) if panel_map else adversary_map.get(a.profile.agent_id)),
                    statuses=statuses_r2, semaphore=semaphore, depth=depth,
                    faction_context=(faction_tracker.build_agent_context(a.profile.agent_id, decisions_r1) if faction_tracker else None),
                ))
                for i, a in enumerate(agents)
            ]
            if not headless:
                await drive_live_table(statuses_r2, "Round 2 Debate Monitor", {"Thinking...", "Debating..."})
            await asyncio.gather(*tasks_r2)
            dur_r2 = time.time() - t0

            for i, a in enumerate(agents):
                d = extract_decision(a, statuses_r2[i], schema)
                decisions_r2.append(d)
                if headless:
                    _emit({"type": "agent_done", "round": 2, "data": d})
                if not headless:
                    render_round_panel("Round 2 — Directed Debate", d, schema, statuses_r2[i]["duration"])

            if headless:
                _emit({"type": "round_summary", "round": 2, "data": {"decisions": decisions_r2, "vote_tally": dict(Counter(d["action"] for d in decisions_r2 if "error" not in d))}})

            transcript_parts_r2 = [
                f"Agent: {d['archetype']} (ID: {d['id']})\n"
                f"- Public Statement: \"{d['statement']}\"\n"
                f"- Action: {d['action']}"
                for d in decisions_r2
            ]
            full_round2_transcript = "\n\n".join(transcript_parts_r2)

            # Record Round 2 factions and evolve adversary map with faction intelligence
            if faction_tracker:
                faction_tracker.record_round(2, decisions_r2)
                if headless:
                    latest = faction_tracker.get_latest()
                    if latest:
                        _emit({"type": "faction_update", "round": 2, "data": {a: {"size": f.size, "cohesion": f.cohesion} for a, f in latest.factions.items()}})
                adversary_map = evolve_adversary_map_v2(adversary_map, decisions_r1, decisions_r2, agents, faction_tracker)
            else:
                adversary_map = evolve_adversary_map(adversary_map, decisions_r1, decisions_r2, agents)

            # Evaluate conditional triggers after Round 2
            r2_triggers = conditional_engine.evaluate(
                round_num=2,
                decisions=decisions_r2,
                prev_decisions=decisions_r1,
                faction_data=(faction_tracker.get_latest().factions if faction_tracker and faction_tracker.get_latest() else None),
            )
            if r2_triggers and headless:
                _emit({"type": "triggers_fired", "round": 2, "triggers": [{"rule": t.rule_name, "effect": t.effect, "context": t.context} for t in r2_triggers]})
    else:
        # Quick mode: use R1 decisions as R2 stand-in for resilience comparison
        decisions_r2 = decisions_r1

    # --- RAG Point 3: Pre-Crisis ---
    crisis_rag_facts = None
    if rag_client and not crisis_override:
        queries = await generate_crisis_query(client, full_round2_transcript, schema)
        all_results = []
        for q in queries:
            all_results.extend(await rag_client.search(q))
        if all_results:
            processed = await extract_facts_with_llm(
                client, all_results, " | ".join(queries),
                context=f"Crisis scenario for: {schema.scenario_name}. Looking for real-world precedents and risk data.",
                max_facts=4,
            )
            crisis_rag_facts = processed.facts if processed.facts else None
            rag_metadata.record("pre_crisis", queries, processed)

    compiler = ExecutiveCompiler(client, schema)

    if crisis_override:
        # Backward compat: user-provided override is used as-is (single event)
        stress_event = crisis_override
        validation_event = None
    else:
        if not headless:
            await asyncio.sleep(2)
            with Live(
                Spinner("aesthetic", text="[bold red]Catalyst Agent synthesizing dual events...[/bold red]"),
                refresh_per_second=10,
            ) as live:
                stress_event, validation_event = await asyncio.gather(
                    compiler.generate_crisis_event(
                        stimulus, full_round2_transcript, valence="stress",
                        rag_crisis_facts=crisis_rag_facts,
                    ),
                    compiler.generate_crisis_event(
                        stimulus, full_round2_transcript, valence="validation",
                        rag_crisis_facts=crisis_rag_facts,
                    ),
                )
                live.update("[bold red]⚡ Dual Events Injected[/bold red]")
        else:
            stress_event, validation_event = await asyncio.gather(
                compiler.generate_crisis_event(
                    stimulus, full_round2_transcript, valence="stress",
                    rag_crisis_facts=crisis_rag_facts,
                ),
                compiler.generate_crisis_event(
                    stimulus, full_round2_transcript, valence="validation",
                    rag_crisis_facts=crisis_rag_facts,
                ),
            )

    # Build combined crisis string for agents
    if validation_event:
        crisis_event = f"NEGATIVE: {stress_event}\nPOSITIVE: {validation_event}"
    else:
        crisis_event = stress_event

    if not headless:
        console.print()
        console.print(
            Panel(
                f"[bold red]{stress_event}[/bold red]",
                title="[bold]⚡ External Stress Event[/bold]",
                border_style="red",
            )
        )
        if validation_event:
            console.print(
                Panel(
                    f"[bold green]{validation_event}[/bold green]",
                    title="[bold]⚡ External Validation Event[/bold]",
                    border_style="green",
                )
            )
    else:
        _emit({"type": "crisis", "stress_event": stress_event, "validation_event": validation_event})

    if headless:
        _emit({"type": "stage", "stage": "round3", "progress": 66})
    statuses_r3 = make_statuses(agents)
    t0 = time.time()
    tasks_r3 = [
        asyncio.create_task(run_crisis(i, a, crisis_event, stimulus, statuses_r3, semaphore, depth=depth))
        for i, a in enumerate(agents)
    ]
    if not headless:
        await drive_live_table(statuses_r3, "Round 3 Crisis Monitor", {"Reacting..."})
    await asyncio.gather(*tasks_r3)
    dur_r3 = time.time() - t0

    decisions_r3: list[dict] = []
    for i, a in enumerate(agents):
        d = extract_decision(a, statuses_r3[i], schema)
        decisions_r3.append(d)
        if headless:
            _emit({"type": "agent_done", "round": 3, "data": d})
        if not headless:
            render_round_panel("Round 3 — Crisis Reaction", d, schema, statuses_r3[i]["duration"])

    if headless:
        _emit({"type": "round_summary", "round": 3, "data": {"decisions": decisions_r3, "vote_tally": dict(Counter(d["action"] for d in decisions_r3 if "error" not in d))}})

    # Record Round 3 factions
    if faction_tracker:
        faction_tracker.record_round(3, decisions_r3)
        if headless:
            latest = faction_tracker.get_latest()
            if latest:
                _emit({"type": "faction_update", "round": 3, "data": {a: {"size": f.size, "cohesion": f.cohesion} for a, f in latest.factions.items()}})

    # Evaluate conditional triggers after Round 3
    r3_triggers = conditional_engine.evaluate(
        round_num=3,
        decisions=decisions_r3,
        prev_decisions=decisions_r2,
        faction_data=(faction_tracker.get_latest().factions if faction_tracker and faction_tracker.get_latest() else None),
    )
    if r3_triggers and headless:
        _emit({"type": "triggers_fired", "round": 3, "triggers": [{"rule": t.rule_name, "effect": t.effect, "context": t.context} for t in r3_triggers]})

    # --- Round 4: Reconciliation (deep mode only, skipped in adversarial mode) ---
    decisions_r4: list[dict] = []
    dur_r4 = 0.0
    if depth == "deep" and mode != "adversarial":
        _progress("Round 4: reconciliation — seeking common ground...")
        if headless:
            _emit({"type": "stage", "stage": "round4", "progress": 75})
        if not headless:
            console.print()
            console.print(Rule("[bold green]ROUND 4 — RECONCILIATION[/bold green]"))

        # Build full transcript for reconciliation context
        all_transcript_parts = []
        for d in decisions_r1:
            all_transcript_parts.append(f"{d.get('archetype', '?')}: [{d.get('action')}] \"{d.get('statement', '')}\"")
        for d in decisions_r2:
            all_transcript_parts.append(f"{d.get('archetype', '?')}: [{d.get('action')}] \"{d.get('statement', '')}\"")
        for d in decisions_r3:
            all_transcript_parts.append(f"{d.get('archetype', '?')}: [{d.get('action')}] \"{d.get('statement', '')}\"")
        reconciliation_transcript = "\n".join(all_transcript_parts)

        statuses_r4 = make_statuses(agents)
        t0 = time.time()
        tasks_r4 = [
            asyncio.create_task(run_reconciliation(
                i, a, stimulus, reconciliation_transcript, statuses_r4, semaphore, depth=depth,
            ))
            for i, a in enumerate(agents)
        ]
        if not headless:
            await drive_live_table(statuses_r4, "Round 4 Reconciliation Monitor", {"Reconciling..."})
        await asyncio.gather(*tasks_r4)
        dur_r4 = time.time() - t0

        for i, a in enumerate(agents):
            d = extract_decision(a, statuses_r4[i], schema)
            decisions_r4.append(d)
            if headless:
                _emit({"type": "agent_done", "round": 4, "data": d})
            if not headless:
                render_round_panel("Round 4 — Reconciliation", d, schema, statuses_r4[i]["duration"])

        if headless:
            _emit({"type": "round_summary", "round": 4, "data": {"decisions": decisions_r4, "vote_tally": dict(Counter(d["action"] for d in decisions_r4 if "error" not in d))}})

        # Record Round 4 factions
        if faction_tracker:
            faction_tracker.record_round(4, decisions_r4)
            if headless:
                latest = faction_tracker.get_latest()
                if latest:
                    _emit({"type": "faction_update", "round": 4, "data": {a: {"size": f.size, "cohesion": f.cohesion} for a, f in latest.factions.items()}})

    # --- Report compilation ---
    _progress("Compiling executive diagnostic report...")
    if headless:
        _emit({"type": "stage", "stage": "report", "progress": 83})
    resilience_metrics = compute_resilience_metrics(decisions_r2, decisions_r3, schema)
    if not headless:
        console.print()
        console.print(Rule("[bold yellow]COMPILING EXECUTIVE DIAGNOSTIC REPORT[/bold yellow]"))
        console.print(
            Panel(
                f"[bold]Verdict:[/bold] {resilience_metrics['verdict']}\n"
                f"[dim]{resilience_metrics['rationale']}[/dim]",
                title="[bold yellow]Deterministic Resilience Metrics[/bold yellow]",
                border_style="yellow",
            )
        )
        await asyncio.sleep(2)
        with Live(
            Spinner("aesthetic", text="[bold yellow]Chief Behavioral Architect analyzing transcripts...[/bold yellow]"),
            refresh_per_second=10,
        ) as live:
            report_md = await compiler.compile_report(
                stimulus, decisions_r1, decisions_r2,
                round3_results=decisions_r3, crisis_event=crisis_event,
                resilience_metrics=resilience_metrics,
                language=stimulus_language,
                depth=depth,
                profiles=profiles,
                round4_results=decisions_r4 or None,
                faction_metrics=faction_tracker.compute_metrics() if faction_tracker else None,
                adversarial_result=adversarial_result,
            )
            live.update("[bold green]✔ Report compiled[/bold green]")
    else:
        report_md = await compiler.compile_report(
            stimulus, decisions_r1, decisions_r2,
            round3_results=decisions_r3, crisis_event=crisis_event,
            resilience_metrics=resilience_metrics,
            language=stimulus_language,
            depth=depth,
            profiles=profiles,
            round4_results=decisions_r4 or None,
            faction_metrics=faction_tracker.compute_metrics() if faction_tracker else None,
            adversarial_result=adversarial_result,
        )

    if not headless:
        console.print()
        console.print(
            Panel(
                report_md,
                title=f"[bold yellow]SIMULATEAI EXECUTIVE DIAGNOSTIC REPORT — {schema.scenario_name}[/bold yellow]",
                border_style="yellow",
                expand=True,
            )
        )
        render_final_summary(schema, agents, decisions_r1, decisions_r2, decisions_r3, dur_r1, dur_r2, dur_r3)

    return {
        "schema": schema,
        "profiles": profiles,
        "agents": agents,
        "decisions_r1": decisions_r1,
        "decisions_r2": decisions_r2,
        "decisions_r3": decisions_r3,
        "decisions_r4": decisions_r4,
        "adversary_map": adversary_map,
        "adversarial_result": adversarial_result,
        "mode": mode,
        "crisis_event": {"stress": stress_event, "validation": validation_event},
        "resilience_metrics": resilience_metrics,
        "quantitative_metrics": compute_quantitative_metrics(
            decisions_r1, decisions_r2, decisions_r3, schema, profiles=profiles
        ),
        "sensitivity_analysis": compute_sensitivity_analysis(
            decisions_r1, decisions_r2, decisions_r3, profiles=profiles
        ),
        "faction_metrics": faction_tracker.compute_metrics() if faction_tracker else None,
        "conditional_dynamics": conditional_engine.get_history() if conditional_engine.history else None,
        "historical_context": historical_context.to_dict() if historical_context and historical_context.precedents else None,
        "report_md": report_md,
        "timings": {
            "r1": dur_r1,
            "r2": dur_r2,
            "r3": dur_r3,
            "r4": dur_r4,
            "total": dur_r1 + dur_r2 + dur_r3 + dur_r4,
        },
        "rag_metadata": rag_metadata.to_dict() if rag_metadata.injections else None,
    }
