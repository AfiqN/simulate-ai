import asyncio

from rich.live import Live
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table

from src.agent.agent import Agent
from src.agent.profile import AgentProfile
from src.cli import console
from src.schema.simulation_schema import SimulationSchema


def format_resources(profile: AgentProfile) -> str:
    if not profile.resources:
        return "—"
    return " | ".join(f"{r.name}: {r.current:,.0f}/{r.maximum:,.0f}" for r in profile.resources)


def ask_multiline(prompt_label: str) -> str:
    console.print(
        f"[bold green]{prompt_label}[/bold green] "
        f"[dim](Paste/type text, then press Ctrl+D on Linux/WSL or Ctrl+Z + Enter on Windows to submit)[/dim]:"
    )
    lines: list[str] = []
    while True:
        try:
            lines.append(input())
        except EOFError:
            break
    return "\n".join(lines).strip()


def render_schema_panel(schema: SimulationSchema) -> None:
    actions = ", ".join(a.name for a in schema.actions)
    clusters = ", ".join(c.cluster_id for c in schema.linguistic_clusters)
    if schema.resource_model.kind != "none" and schema.resource_model.resources:
        resource_summary = f"{schema.resource_model.kind} — " + ", ".join(
            r.name for r in schema.resource_model.resources
        )
    else:
        resource_summary = "none"

    body = (
        f"[bold]Scenario:[/bold] {schema.scenario_name}\n"
        f"[bold]Description:[/bold] {schema.scenario_description}\n"
        f"[bold]Verdict Label:[/bold] {schema.verdict_label}\n"
        f"[bold]Action Vocabulary:[/bold] {actions}\n"
        f"[bold]Linguistic Clusters:[/bold] {clusters}\n"
        f"[bold]Resource Model:[/bold] {resource_summary}\n"
        f"[bold]State Vocabulary:[/bold] {', '.join(schema.state_vocabulary)}\n"
        f"[bold]Crisis Dimensions:[/bold] {', '.join(schema.crisis_dimensions)}"
    )
    console.print(
        Panel(
            body,
            title="[bold yellow]Scenario Schema (Architect Output)[/bold yellow]",
            border_style="yellow",
        )
    )

    if schema.macro_context:
        console.print(
            Panel(
                schema.macro_context_text(),
                title="[bold yellow]Macro Environment Anchors[/bold yellow]",
                border_style="yellow",
            )
        )


def render_agent_table(profiles: list[AgentProfile], schema: SimulationSchema) -> None:
    table = Table(title=f"Swarm Members — {schema.scenario_name}", border_style="cyan")
    table.add_column("Agent ID", style="bold dim")
    table.add_column("Archetype", style="bold yellow")
    table.add_column("Cluster", style="blue")
    table.add_column("State", style="magenta")
    table.add_column("Attributes", style="cyan")
    table.add_column("Resources", style="green")

    for p in profiles:
        attr = p.attributes
        attr_str = (
            f"Rat: {attr.rationality_index:.2f} | "
            f"Agg: {attr.aggressiveness:.2f} | "
            f"Risk: {attr.risk_tolerance:.2f}"
        )
        table.add_row(
            p.agent_id,
            p.archetype.replace("_", " "),
            p.linguistic_cluster_id,
            p.current_internal_state,
            attr_str,
            format_resources(p),
        )
    console.print(table)


def make_parallel_status_table(statuses: list[dict], title: str = "Concurrent Execution Monitor") -> Table:
    table = Table(title=title, border_style="cyan")
    table.add_column("Agent ID", style="bold dim")
    table.add_column("Archetype", style="bold yellow")
    table.add_column("Status", style="bold")
    table.add_column("Time", style="green")

    for s in statuses:
        st = s["status"]
        if st == "Pending...":
            style = "[dim]Pending...[/dim]"
        elif st in ("Thinking...", "Debating...", "Reacting..."):
            style = f"[yellow]{st} ⏳[/yellow]"
        elif st == "Completed":
            style = "[green]✔ Completed[/green]"
        else:
            style = f"[red]❌ {st}[/red]"
        dur = f"{s['duration']:.2f}s" if s["duration"] > 0 else "---"
        table.add_row(s["id"], s["archetype"].replace("_", " "), style, dur)
    return table


def action_style(action: str, schema: SimulationSchema) -> str:
    action_def = next((a for a in schema.actions if a.name == action), None)
    if action_def is None:
        return "yellow"
    if action_def.is_terminal:
        return "red"
    if action_def.affects_resource:
        return "green"
    return "yellow"


def render_round_panel(round_label: str, decision: dict, schema: SimulationSchema, duration: float) -> None:
    style = action_style(decision["action"], schema)
    console.print(
        Panel(
            f"[italic dim]Internal Reflection:[/italic dim]\n"
            f"[dim]\"{decision['monologue']}\"[/dim]\n\n"
            f"[bold cyan]Public Statement:[/bold cyan]\n"
            f"\"{decision['statement']}\"\n\n"
            f"• Utility (U) : [bold]{decision['utility']:.4f}[/bold]\n"
            f"• Decision    : [{style}][bold]{decision['action']}[/bold][/{style}]\n"
            f"• State       : [magenta]{decision['new_state']}[/magenta]\n"
            f"• Latency     : [green]{duration:.2f}s[/green]",
            title=f"[bold yellow]{decision['archetype']} (ID: {decision['id']}) — {round_label}[/bold yellow]",
            border_style=style,
        )
    )


async def drive_live_table(statuses: list[dict], title: str, in_progress_labels: set[str]) -> None:
    with Live(make_parallel_status_table(statuses, title), refresh_per_second=5) as live:
        while any(s["status"] in in_progress_labels or s["status"] == "Pending..." for s in statuses):
            await asyncio.sleep(0.2)
            live.update(make_parallel_status_table(statuses, title))
        live.update(make_parallel_status_table(statuses, title))


def render_final_summary(
    schema: SimulationSchema,
    agents: list[Agent],
    decisions_r1: list[dict],
    decisions_r2: list[dict],
    decisions_r3: list[dict],
    dur_r1: float,
    dur_r2: float,
    dur_r3: float,
) -> None:
    console.print(Rule("[bold magenta]SIMULATION CONCLUDED[/bold magenta]"))
    console.print(
        f"• Round 1 Time : [green]{dur_r1:.2f}s[/green]\n"
        f"• Round 2 Time : [green]{dur_r2:.2f}s[/green]\n"
        f"• Round 3 Time : [green]{dur_r3:.2f}s[/green]\n"
        f"• Total        : [yellow]{dur_r1 + dur_r2 + dur_r3:.2f}s[/yellow] "
        f"for [yellow]{len(agents)}[/yellow] agents across 3 rounds.\n"
    )

    r1_lookup = {d["id"]: d for d in decisions_r1}
    r2_lookup = {d["id"]: d for d in decisions_r2}

    res_table = Table(title="3-Round Verdict Comparison", border_style="magenta")
    res_table.add_column("Archetype", style="bold yellow")
    res_table.add_column("R1", style="bold")
    res_table.add_column("R2", style="bold")
    res_table.add_column("R3", style="bold")
    res_table.add_column("Final State", style="magenta")
    res_table.add_column("Resources", style="green")

    def tag(action: str) -> str:
        style = action_style(action, schema)
        return f"[{style}]{action}[/{style}]"

    for d in decisions_r3:
        aid = d["id"]
        r1 = r1_lookup.get(aid, {})
        r2 = r2_lookup.get(aid, {})
        profile = next(a.profile for a in agents if a.profile.agent_id == aid)
        res_table.add_row(
            d["archetype"],
            tag(r1.get("action", "?")),
            tag(r2.get("action", "?")),
            tag(d["action"]),
            d["new_state"],
            format_resources(profile),
        )

    console.print(res_table)
