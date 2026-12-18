"""LLM factory and agent module exports."""

from app.agent.config import LLMConfig
from app.agent.llm_client import (
    BaseLLMClient,
    GeminiLLMClient,
    LLMMetrics,
    InvestigationResult,
)
from app.agent.prompts import (
    INVESTIGATION_SYSTEM_PROMPT,
    INSUFFICIENT_EVIDENCE_FALLBACK,
    AGENT_ROLE,
    AGENT_GOAL,
    AGENT_BACKSTORY,
    AGENT_TASK_TEMPLATE,
)
from app.agent.agent import QABugInvestigationAgent, build_crewai_llm
from app.agent.state import (
    InvestigationState,
    InvestigationStep,
    generate_trace_id,
    get_trace_logger,
    format_tool_error,
    sanitize_for_log,
)


def get_llm_client(config: LLMConfig = None) -> BaseLLMClient:
    """Factory to retrieve configured LLM client instance."""
    cfg = config or LLMConfig.from_env()
    provider = cfg.provider.lower()

    if provider == "gemini":
        return GeminiLLMClient(cfg)
    else:
        raise ValueError(
            f"Unsupported LLM provider: '{provider}'. Supported providers: 'gemini'."
        )


__all__ = [
    "LLMConfig",
    "BaseLLMClient",
    "GeminiLLMClient",
    "LLMMetrics",
    "InvestigationResult",
    "INVESTIGATION_SYSTEM_PROMPT",
    "INSUFFICIENT_EVIDENCE_FALLBACK",
    "AGENT_ROLE",
    "AGENT_GOAL",
    "AGENT_BACKSTORY",
    "AGENT_TASK_TEMPLATE",
    "get_llm_client",
    "QABugInvestigationAgent",
    "build_crewai_llm",
    "InvestigationState",
    "InvestigationStep",
    "generate_trace_id",
    "get_trace_logger",
    "format_tool_error",
    "sanitize_for_log",
]

