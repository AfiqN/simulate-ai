"""Interactive CLI entry points for running SimulateAI simulations."""

from __future__ import annotations

from rich.panel import Panel
from rich.prompt import IntPrompt

from config import DEFAULT_MODEL, LLM_PROVIDER, MAX_CONCURRENCY, OLLAMA_HOST
from src.agent.swarm import SwarmGenerationError
from src.cli import console
from src.cli.rendering import ask_multiline
from src.engine.pipeline import run_simulation_pipeline
from src.llm.client import OllamaClient
from src.schema.architect import SchemaDesignError


async def check_llm_provider(client: OllamaClient) -> bool:
    host_display = "Google AI Studio" if LLM_PROVIDER == "gemini" else OLLAMA_HOST
    console.print(f"[dim]Connecting to {host_display}...[/dim]", end=" ")
    available = await client.is_available()
    if not available:
        console.print("[red]FAILED[/red]")
        if LLM_PROVIDER == "gemini":
            console.print(
                "[red]Error:[/red] Failed to authenticate with the Gemini API.\n"
                "Check your API key in config.py."
            )
        else:
            console.print(
                f"[red]Error:[/red] Ollama is not reachable at [yellow]{OLLAMA_HOST}[/yellow].\n"
                "Start it with: [bold]ollama serve[/bold]"
            )
        return False
    console.print("[green]OK[/green]")
    return True


async def run_swarm_simulation() -> None:
    client = OllamaClient(host=OLLAMA_HOST, model=DEFAULT_MODEL)
    if not await check_llm_provider(client):
        await client.aclose()
        return

    console.print(
        Panel.fit(
            f"[bold magenta]Swarm Simulation Cockpit (Schema-First PoC)[/bold magenta]\n"
            f"Runs an Architect → Swarm → 3-Round debate → Crisis pipeline for any scenario.\n"
            f"Active model: [yellow]{DEFAULT_MODEL}[/yellow]\n",
            border_style="magenta",
            title="[bold]Simulation Cockpit[/bold]",
        )
    )

    console.print()
    console.print(
        "[bold yellow]Enter the concept, proposal, policy, pitch, or question you want simulated:[/bold yellow]"
    )
    console.print(
        "[dim]Examples: a product pitch, a draft policy, a hackathon idea, a strategic decision, "
        "a research question. The Architect will design the scenario vocabulary around your input.[/dim]"
    )
    stimulus = ask_multiline("Stimulus")
    if not stimulus.strip():
        console.print("[red]Stimulus cannot be empty. Returning to menu.[/red]")
        return

    agent_count = IntPrompt.ask(
        "[bold yellow]How many agent personas should populate the swarm? (1-20)[/bold yellow]",
        default=3,
    )
    agent_count = max(1, min(agent_count, 20))

    concurrency = IntPrompt.ask(
        f"[bold yellow]Max concurrent LLM threads (1-{MAX_CONCURRENCY})[/bold yellow]",
        default=2,
    )
    concurrency = max(1, min(concurrency, MAX_CONCURRENCY))

    console.print()
    console.print(
        "[dim]Optional: inject a custom crisis event for Round 3 (leave blank for auto-generated):[/dim]"
    )
    crisis_input = ask_multiline("Crisis Override (optional)")
    crisis_override = crisis_input.strip() if crisis_input.strip() else None

    console.print()
    try:
        await run_simulation_pipeline(client, stimulus, agent_count, concurrency, crisis_override=crisis_override)
    except SchemaDesignError as e:
        console.print(f"[red]Architect failed: {e}[/red]")
    except SwarmGenerationError as e:
        console.print(f"[red]Swarm generation failed: {e}[/red]")
    finally:
        await client.aclose()

    console.print("\n[dim]Press Enter to return to the main menu.[/dim]")
    try:
        input()
    except EOFError:
        pass
