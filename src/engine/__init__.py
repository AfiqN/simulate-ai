"""Core simulation engine package."""

from src.engine.adversarial import run_adversarial_debate
from src.engine.pipeline import run_simulation_pipeline

__all__ = ["run_simulation_pipeline", "run_adversarial_debate"]
