"""Google ADK specialist topology and bounded tool-contract layer for TriagePilot.

TriagePilot uses a deliberate neuro-symbolic division of labor:
  1. Vertex AI Gemini (`gemini-2.5-flash` / `gemini-2.5-pro`, configurable via env)
     executes intake classification, entity extraction, cross-source hypothesis
     reconciliation, and customer/engineering report synthesis.
  2. Google ADK (`ParallelAgent` + 5 domain `Agent` definitions wrapped in the shared
     `ToolBudget(12)`) defines the selective parallel specialist topology and exposes
     it to the Google A2A Protocol (`/.well-known/agent.json`).
  3. Deterministic Python hexagonal adapters (`engine/agents/specialists.py`) and
     `verifier.py` execute read-only evidence collection and 3-tier pointer
     verification so zero hallucinated tool arguments or unverified citations enter
     the evidentiary record.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from engine.adk_tools import (
    bind_code_tool,
    bind_history_tool,
    bind_knowledge_tool,
    bind_logs_tool,
    bind_record_tool,
)
from engine.ai_runtime import get_flash_model
from engine.tool_budget import ToolBudget, budgeted_adapters

logger = logging.getLogger(__name__)

try:  # pragma: no cover - native google-adk package when installed
    from google.adk.agents import Agent, ParallelAgent  # type: ignore[import]

    ADK_AVAILABLE = True
    ADK_NATIVE_PACKAGE = True
except ImportError:  # pragma: no cover - portable ADK contract stand-ins
    @dataclass
    class Agent:  # type: ignore[no-redef]
        name: str
        model: str = "gemini-2.5-flash"
        instruction: str = ""
        tools: list[Any] = field(default_factory=list)

    @dataclass
    class ParallelAgent:  # type: ignore[no-redef]
        name: str
        sub_agents: list[Any] = field(default_factory=list)

    ADK_AVAILABLE = True
    ADK_NATIVE_PACKAGE = False

# Specialist tool execution is intentionally bound through deterministic hexagonal
# port adapters rather than unconstrained open-loop LLM tool calls.
ADK_REGISTRATION_ONLY = True

_SWARM_DEFINITIONS: dict[str, tuple[Any, str, str, str]] = {
    "HistoryAgent": (
        bind_history_tool,
        "Retrieve bounded similar tickets, Known Errors (KE-*), and deployment change records.",
        "history",
        "history_tool",
    ),
    "KnowledgeAgent": (
        bind_knowledge_tool,
        "Retrieve bounded runbook/architecture document summaries and policy sections.",
        "knowledge",
        "knowledge_tool",
    ),
    "LogsAgent": (
        bind_logs_tool,
        "Retrieve bounded structured error logs and signature digests for the active incident.",
        "logs",
        "logs_tool",
    ),
    "CodeAgent": (
        bind_code_tool,
        "Inspect the pinned Git repository, recent diff hunks, and commit SHAs.",
        "code",
        "code_tool",
    ),
    "RecordAgent": (
        bind_record_tool,
        "Retrieve masked transaction ledger snapshots by reference ID (zero raw SQL).",
        "record",
        "record_tool",
    ),
}


def build_adk_specialist_swarm(
    adapters: dict[str, Any] | None = None,
    active_agents: list[str] | None = None,
    *,
    budget: ToolBudget | None = None,
) -> Any | None:
    """Build the Google ADK ParallelAgent topology with budgeted read-only port tools."""
    if not ADK_AVAILABLE:
        return None

    if adapters is None:
        from engine.adapters.fixture_adapter import get_adapters
        adapters = get_adapters()
    if active_agents is None:
        active_agents = list(_SWARM_DEFINITIONS.keys())
    if budget is None:
        budget = ToolBudget(12)

    gated_adapters = budgeted_adapters(adapters, budget)
    active_model = get_flash_model()

    children = []
    for name in active_agents:
        if name not in _SWARM_DEFINITIONS:
            continue
        binder, instruction, adapter_key, _tool_name = _SWARM_DEFINITIONS[name]
        try:
            children.append(
                Agent(
                    name=name,
                    model=active_model,
                    instruction=instruction,
                    tools=[binder(gated_adapters[adapter_key])],
                )
            )
        except TypeError:
            logger.warning("Installed google-adk version cannot build %s", name)
            return None
    try:
        return ParallelAgent(name="TriagePilotSpecialistSwarm", sub_agents=children)
    except TypeError:
        return None


def describe_adk_swarm(active_agents: list[str] | None = None) -> dict[str, Any]:
    """Return structured metadata describing the Google ADK ParallelAgent topology."""
    selected = set(active_agents) if active_agents is not None else set(_SWARM_DEFINITIONS.keys())
    active_model = get_flash_model()
    sub_agents = []
    for name, (_binder, instruction, adapter_key, tool_name) in _SWARM_DEFINITIONS.items():
        sub_agents.append(
            {
                "name": name,
                "model": active_model,
                "port": adapter_key,
                "tool": tool_name,
                "max_calls": 3,
                "active_for_ticket": name in selected,
                "instruction": instruction,
            }
        )
    return {
        "adk_available": ADK_AVAILABLE,
        "native_package_installed": ADK_NATIVE_PACKAGE,
        "root_agent": "TriagePilotSpecialistSwarm",
        "agent_type": "ParallelAgent",
        "orchestrator_type": "ParallelAgent",
        "model": active_model,
        "total_budget_calls": 12,
        "execution_mode": "neuro_symbolic_hybrid_with_deterministic_verifier",
        "execution_note": (
            "Gemini Flash/Pro plans and reasons; Google ADK ParallelAgent defines the bounded "
            "5-specialist tool topology under ToolBudget(12); deterministic Python adapters "
            "and verifier.py collect and verify evidence."
        ),
        "sub_agents": sub_agents,
    }

