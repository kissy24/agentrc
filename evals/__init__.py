"""Manual synthetic evaluations for agentrc."""

from .scenarios import SCENARIOS
from .scoring import Event, Grade, grade, render_prompt

__all__ = ("SCENARIOS", "Event", "Grade", "grade", "render_prompt")
