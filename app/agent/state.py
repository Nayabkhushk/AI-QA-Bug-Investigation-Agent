"""Investigation state, trace ID generation, and centralized logging utilities.

Tracks per-investigation execution steps, enforces tool-call limits and
duplicate-call prevention, collects retrieved evidence/sources, and provides
centralized trace-aware logging with secret redaction.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


# Patterns for common API keys / secrets that must never appear in logs
_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[0-9A-Za-z\-_]{16,}"),
    re.compile(
        r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?([^\s,'\";]+)['\"]?"
    ),
]


def generate_trace_id() -> str:
    """Generate a short, unique trace ID for an investigation."""
    return f"inv-{uuid.uuid4().hex[:12]}"


def sanitize_for_log(value: Any, max_len: int = 200) -> str:
    """Redact potential secrets and truncate long strings before logging."""
    text = str(value) if value is not None else ""
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)

    text = " ".join(text.split())
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def get_trace_logger(name: str = "qa_agent") -> logging.Logger:
    """Return a centrally configured logger for agent and tool tracing."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.INFO)
    return logger


def format_tool_error(
    trace_id: str,
    tool_name: str,
    error: Exception | str,
    logger: Optional[logging.Logger] = None,
) -> str:
    """Log a tool failure with trace ID and return a safe message for the agent."""
    log = logger or get_trace_logger()
    safe_error = sanitize_for_log(error, max_len=300)
    log.error(f"[trace_id={trace_id}] Tool '{tool_name}' failed: {safe_error}")
    return (
        f"Tool '{tool_name}' encountered an error and could not complete: "
        f"{safe_error}. Continue using available evidence or try a different approach."
    )


@dataclass
class InvestigationStep:
    """Single recorded step within an investigation trace."""

    step_number: int
    step_type: str
    status: str
    message: str = ""
    tool_name: Optional[str] = None
    args_summary: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_number": self.step_number,
            "step_type": self.step_type,
            "tool_name": self.tool_name,
            "args_summary": self.args_summary,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 2),
            "message": self.message,
            "timestamp": self.timestamp,
        }


@dataclass
class InvestigationState:
    """Mutable per-investigation state, guardrails, and step trace."""

    query: str
    trace_id: str = field(default_factory=generate_trace_id)
    max_tool_calls: int = 5
    tool_calls_made: int = 0
    blocked_calls: int = 0
    steps: List[InvestigationStep] = field(default_factory=list)
    retrieved_chunks: List[Dict[str, Any]] = field(default_factory=list)
    cited_sources: List[str] = field(default_factory=list)
    _seen_calls: set[str] = field(default_factory=set, repr=False)
    _seen_chunk_keys: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        self._logger = get_trace_logger()

    @staticmethod
    def _normalize_args(args: Dict[str, Any]) -> Dict[str, Any]:
        normalized: Dict[str, Any] = {}
        for key in sorted(args.keys()):
            val = args[key]
            if isinstance(val, str):
                normalized[key] = " ".join(val.strip().lower().split())
            else:
                normalized[key] = val
        return normalized

    @classmethod
    def make_call_signature(cls, tool_name: str, args: Dict[str, Any]) -> str:
        """Create a canonical signature for duplicate tool-call detection."""
        normalized = cls._normalize_args(args)
        return f"{tool_name}:{json.dumps(normalized, sort_keys=True, default=str)}"

    @staticmethod
    def _summarize_args(args: Dict[str, Any]) -> Dict[str, Any]:
        return {k: sanitize_for_log(v, max_len=120) for k, v in args.items()}

    def log_event(
        self,
        step_type: str,
        message: str,
        status: str = "info",
        duration_ms: float = 0.0,
    ) -> InvestigationStep:
        """Record a general investigation lifecycle event."""
        safe_msg = sanitize_for_log(message, max_len=250)
        step = InvestigationStep(
            step_number=len(self.steps) + 1,
            step_type=step_type,
            status=status,
            message=safe_msg,
            duration_ms=duration_ms,
        )
        self.steps.append(step)
        self._logger.info(
            f"[trace_id={self.trace_id}] step={step.step_number} "
            f"type={step_type} status={status} msg={safe_msg}"
        )
        return step

    def can_execute_tool(
        self, tool_name: str, args: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str]:
        """Check tool-call budget and duplicate-call guards before execution."""
        call_args = args or {}

        if self.tool_calls_made >= self.max_tool_calls:
            self.blocked_calls += 1
            reason = (
                f"Tool call limit reached ({self.max_tool_calls} max calls). "
                "Synthesize your answer using the evidence already retrieved."
            )
            step = InvestigationStep(
                step_number=len(self.steps) + 1,
                step_type="tool_blocked",
                tool_name=tool_name,
                args_summary=self._summarize_args(call_args),
                status="blocked",
                message=reason,
            )
            self.steps.append(step)
            self._logger.warning(
                f"[trace_id={self.trace_id}] step={step.step_number} "
                f"BLOCKED tool={tool_name} reason=max_tool_calls_reached"
            )
            return False, reason

        signature = self.make_call_signature(tool_name, call_args)
        if signature in self._seen_calls:
            self.blocked_calls += 1
            reason = (
                f"Duplicate call to '{tool_name}' with the same arguments was blocked. "
                "Use a different query, filter, or tool, or finish with existing evidence."
            )
            step = InvestigationStep(
                step_number=len(self.steps) + 1,
                step_type="tool_blocked",
                tool_name=tool_name,
                args_summary=self._summarize_args(call_args),
                status="blocked",
                message=reason,
            )
            self.steps.append(step)
            self._logger.warning(
                f"[trace_id={self.trace_id}] step={step.step_number} "
                f"BLOCKED tool={tool_name} reason=duplicate_call"
            )
            return False, reason

        return True, ""

    def record_tool_call(
        self,
        tool_name: str,
        args: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        status: str = "success",
        message: str = "",
        chunks: Optional[List[Dict[str, Any]]] = None,
    ) -> InvestigationStep:
        """Record an executed tool call, update counters, and collect evidence."""
        call_args = args or {}
        signature = self.make_call_signature(tool_name, call_args)
        self._seen_calls.add(signature)
        self.tool_calls_made += 1

        if chunks:
            self.add_evidence(chunks)

        safe_msg = sanitize_for_log(message, max_len=250)
        step = InvestigationStep(
            step_number=len(self.steps) + 1,
            step_type="tool_call",
            tool_name=tool_name,
            args_summary=self._summarize_args(call_args),
            status=status,
            duration_ms=duration_ms,
            message=safe_msg,
        )
        self.steps.append(step)

        log_fn = self._logger.error if status == "error" else self._logger.info
        log_fn(
            f"[trace_id={self.trace_id}] step={step.step_number} "
            f"tool={tool_name} calls={self.tool_calls_made}/{self.max_tool_calls} "
            f"status={status} duration_ms={round(duration_ms, 2)} "
            f"args={step.args_summary}"
        )
        return step

    def add_evidence(self, chunks: List[Dict[str, Any]]) -> None:
        """Store unique retrieved chunks and extract their document IDs."""
        for chunk in chunks:
            doc_id = (
                chunk.get("document_id")
                or chunk.get("doc_id")
                or ""
            )
            chunk_key = str(
                chunk.get("chunk_id")
                or f"{doc_id}:{str(chunk.get('text') or chunk.get('content') or '')[:80]}"
            )
            if chunk_key not in self._seen_chunk_keys:
                self._seen_chunk_keys.add(chunk_key)
                self.retrieved_chunks.append(chunk)
            if doc_id and doc_id not in self.cited_sources:
                self.cited_sources.append(doc_id)

    def to_dict(self) -> Dict[str, Any]:
        """Return a serializable summary of the investigation trace."""
        return {
            "trace_id": self.trace_id,
            "query": self.query,
            "tool_calls_made": self.tool_calls_made,
            "max_tool_calls": self.max_tool_calls,
            "blocked_calls": self.blocked_calls,
            "sources": list(self.cited_sources),
            "evidence_count": len(self.retrieved_chunks),
            "steps": [s.to_dict() for s in self.steps],
        }

