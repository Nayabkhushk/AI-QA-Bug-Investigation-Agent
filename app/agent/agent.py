"""CrewAI QA Bug Investigation Agent orchestration with strict grounding and trace logging."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from crewai import Agent, Crew, LLM, Task

from app.agent.config import LLMConfig
from app.agent.prompts import (
    AGENT_BACKSTORY,
    AGENT_GOAL,
    AGENT_ROLE,
    AGENT_TASK_TEMPLATE,
    INSUFFICIENT_EVIDENCE_FALLBACK,
)
from app.agent.state import InvestigationState, get_trace_logger, sanitize_for_log
from app.rag.reranker import DocumentReranker
from app.rag.retrieval import HybridRetriever
from app.tools import create_investigation_tools


def build_crewai_llm(config: LLMConfig) -> LLM:
    """Create a CrewAI LLM instance from LLMConfig without exposing secrets."""
    if config.provider == "gemini" and not config.api_key:
        raise ValueError(
            "GEMINI_API_KEY is not configured. Please set GEMINI_API_KEY in your .env file."
        )

    model_name = config.model
    if config.provider == "gemini" and not model_name.startswith("gemini/"):
        model_name = f"gemini/{model_name}"

    llm_kwargs: Dict[str, Any] = {
        "model": model_name,
        "api_key": config.api_key,
        "temperature": config.temperature,
        "max_tokens": config.max_output_tokens,
    }
    if config.frequency_penalty and config.frequency_penalty > 0.0:
        llm_kwargs["frequency_penalty"] = config.frequency_penalty

    return LLM(**llm_kwargs)


def _extract_token_metrics(
    crew_output: Any,
    config: LLMConfig,
) -> Dict[str, Any]:
    """Extract token counts and calculate estimated cost from CrewAI output."""
    usage = getattr(crew_output, "token_usage", None)
    if usage is None:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
        }

    if isinstance(usage, dict):
        in_tokens = int(usage.get("prompt_tokens", 0) or 0)
        out_tokens = int(usage.get("completion_tokens", 0) or 0)
        total_tokens = int(usage.get("total_tokens", in_tokens + out_tokens) or (in_tokens + out_tokens))
    else:
        in_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", in_tokens + out_tokens) or (in_tokens + out_tokens))

    cost = round(
        (in_tokens / 1_000_000.0) * config.cost_per_million_input
        + (out_tokens / 1_000_000.0) * config.cost_per_million_output,
        6,
    )
    return {
        "input_tokens": in_tokens,
        "output_tokens": out_tokens,
        "total_tokens": total_tokens,
        "estimated_cost_usd": cost,
    }


class QABugInvestigationAgent:
    """Controlled CrewAI agent that investigates bug reports using 3 retrieval tools."""

    def __init__(
        self,
        retriever: HybridRetriever,
        reranker: DocumentReranker,
        config: Optional[LLMConfig] = None,
        llm: Optional[Any] = None,
        max_tool_calls: Optional[int] = None,
        max_results_per_tool: int = 5,
        verbose: bool = False,
    ):
        self.retriever = retriever
        self.reranker = reranker
        self.config = config or LLMConfig.from_env()
        self._llm_override = llm
        self.max_tool_calls = (
            max_tool_calls if max_tool_calls is not None else self.config.max_tool_calls
        )
        self.max_results_per_tool = max_results_per_tool
        self.verbose = verbose
        self.logger = get_trace_logger()

    def _get_llm(self) -> Any:
        if self._llm_override is not None:
            return self._llm_override
        return build_crewai_llm(self.config)

    def investigate(self, bug_report: str) -> Dict[str, Any]:
        """Run a controlled CrewAI investigation for a bug report."""
        clean_query = (bug_report or "").strip()
        state = InvestigationState(
            query=clean_query,
            max_tool_calls=self.max_tool_calls,
        )
        start_time = time.perf_counter()

        state.log_event(
            step_type="agent_start",
            message=f"Starting CrewAI investigation for query: {sanitize_for_log(clean_query, 120)}",
        )

        if not clean_query:
            total_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            state.log_event(
                step_type="agent_complete",
                message="Empty query; returned insufficient evidence fallback.",
                status="info",
                duration_ms=total_ms,
            )
            return self._build_result(
                state=state,
                response_text=INSUFFICIENT_EVIDENCE_FALLBACK,
                is_fallback=True,
                total_ms=total_ms,
                token_metrics={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0},
            )

        try:
            llm = self._get_llm()
            tools = create_investigation_tools(
                retriever=self.retriever,
                reranker=self.reranker,
                state=state,
                max_results=self.max_results_per_tool,
            )

            agent = Agent(
                role=AGENT_ROLE,
                goal=AGENT_GOAL,
                backstory=AGENT_BACKSTORY,
                tools=tools,
                llm=llm,
                allow_delegation=False,
                verbose=self.verbose,
                max_iter=max(self.max_tool_calls + 3, 8),
            )

            task_description = AGENT_TASK_TEMPLATE.format(
                bug_report=clean_query,
                max_tool_calls=self.max_tool_calls,
                fallback_response=INSUFFICIENT_EVIDENCE_FALLBACK,
            )

            task = Task(
                description=task_description,
                expected_output=(
                    "A structured BUG ANALYSIS grounded in retrieved evidence with exact Sources, "
                    "or the INSUFFICIENT EVIDENCE fallback response."
                ),
                agent=agent,
            )

            crew = Crew(
                agents=[agent],
                tasks=[task],
                verbose=self.verbose,
            )

            crew_output = crew.kickoff()
            total_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            raw_response = str(getattr(crew_output, "raw", "") or crew_output or "").strip()
            token_metrics = _extract_token_metrics(crew_output, self.config)

            # Enforce evidence grounding: agent cannot bypass missing evidence
            if len(state.retrieved_chunks) == 0 or not raw_response:
                response_text = INSUFFICIENT_EVIDENCE_FALLBACK
                is_fallback = True
                sources: List[str] = []
                state.log_event(
                    step_type="grounding_guard",
                    message="No retrieved evidence collected; enforced insufficient evidence fallback.",
                    status="info",
                )
            else:
                is_fallback = "INSUFFICIENT EVIDENCE" in raw_response.upper()
                response_text = raw_response
                sources = [] if is_fallback else list(state.cited_sources)

            state.log_event(
                step_type="agent_complete",
                message=(
                    f"Completed investigation: tool_calls={state.tool_calls_made}, "
                    f"blocked={state.blocked_calls}, is_fallback={is_fallback}"
                ),
                status="success",
                duration_ms=total_ms,
            )

            return self._build_result(
                state=state,
                response_text=response_text,
                is_fallback=is_fallback,
                sources=sources,
                total_ms=total_ms,
                token_metrics=token_metrics,
            )

        except Exception as exc:
            total_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            safe_err = sanitize_for_log(exc, max_len=250)
            self.logger.error(f"[trace_id={state.trace_id}] Agent execution failed: {safe_err}")
            state.log_event(
                step_type="agent_error",
                message=safe_err,
                status="error",
                duration_ms=total_ms,
            )
            return self._build_result(
                state=state,
                response_text=(
                    "INVESTIGATION ERROR: Unable to complete the agent investigation "
                    f"({safe_err})."
                ),
                is_fallback=True,
                sources=[],
                total_ms=total_ms,
                token_metrics={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0},
                error=safe_err,
            )

    @staticmethod
    def _build_result(
        *,
        state: InvestigationState,
        response_text: str,
        is_fallback: bool,
        total_ms: float,
        token_metrics: Dict[str, Any],
        sources: Optional[List[str]] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "trace_id": state.trace_id,
            "query": state.query,
            "response": response_text,
            "is_fallback": is_fallback,
            "sources": sources if sources is not None else [],
            "chunks_used": len(state.retrieved_chunks),
            "tool_calls_made": state.tool_calls_made,
            "blocked_calls": state.blocked_calls,
            "steps": [s.to_dict() for s in state.steps],
            "metrics": {
                "total_pipeline_latency_ms": total_ms,
                "tokens": {
                    "input_tokens": token_metrics["input_tokens"],
                    "output_tokens": token_metrics["output_tokens"],
                    "total_tokens": token_metrics["total_tokens"],
                },
                "estimated_cost_usd": token_metrics["estimated_cost_usd"],
            },
        }
        if error is not None:
            result["error"] = error
        return result

