"""Unit tests for Phase 7 Step 1: InvestigationState, trace IDs, and centralized logging."""

import logging

from app.agent.state import (
    InvestigationState,
    format_tool_error,
    generate_trace_id,
    sanitize_for_log,
)


def test_generate_trace_id_unique():
    """Each generated trace ID should start with 'inv-' and be unique."""
    ids = {generate_trace_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(tid.startswith("inv-") and len(tid) == 16 for tid in ids)


def test_sanitize_for_log_redacts_secrets_and_truncates():
    """Secrets and overly long document content should never appear verbatim in logs."""
    raw = "api_key=AIzaSyD1234567890abcdefghij1234567 and token=secret_value_123"
    cleaned = sanitize_for_log(raw)
    assert "AIzaSyD" not in cleaned
    assert "secret_value_123" not in cleaned
    assert "[REDACTED]" in cleaned

    long_text = "x" * 300
    truncated = sanitize_for_log(long_text, max_len=50)
    assert len(truncated) == 50
    assert truncated.endswith("...")


def test_duplicate_tool_call_blocked():
    """Identical repeated calls (even with whitespace/case differences) are blocked."""
    state = InvestigationState(query="Login fails after reset", max_tool_calls=5)

    allowed, reason = state.can_execute_tool("search_bugs", {"query": "Password Reset"})
    assert allowed is True
    assert reason == ""

    state.record_tool_call(
        tool_name="search_bugs",
        args={"query": "Password Reset"},
        duration_ms=12.5,
        status="success",
        message="Found 2 chunks",
        chunks=[{"chunk_id": "BUG-102_0", "document_id": "BUG-102", "text": "Token issue"}],
    )

    allowed_dup, reason_dup = state.can_execute_tool(
        "search_bugs", {"query": "  password   reset "}
    )
    assert allowed_dup is False
    assert "Duplicate call" in reason_dup
    assert state.blocked_calls == 1
    assert state.tool_calls_made == 1


def test_max_tool_calls_enforced():
    """Tool calls beyond max_tool_calls (5) are blocked."""
    state = InvestigationState(query="Checkout 500 error", max_tool_calls=5)

    for i in range(5):
        allowed, _ = state.can_execute_tool("search_knowledge_base", {"query": f"q{i}"})
        assert allowed is True
        state.record_tool_call(
            tool_name="search_knowledge_base",
            args={"query": f"q{i}"},
            duration_ms=5.0,
        )

    allowed_extra, reason = state.can_execute_tool(
        "search_knowledge_base", {"query": "q_extra"}
    )
    assert allowed_extra is False
    assert "limit reached" in reason.lower()
    assert state.tool_calls_made == 5
    assert state.blocked_calls == 1


def test_evidence_deduplication_and_trace_serialization(caplog):
    """Evidence chunks and sources are deduplicated and trace logs include trace_id."""
    state = InvestigationState(query="API 401 after refresh")

    with caplog.at_level(logging.INFO, logger="qa_agent"):
        state.log_event("agent_start", "Starting QA investigation")
        state.record_tool_call(
            tool_name="search_knowledge_base",
            args={"query": "refresh token 401"},
            duration_ms=18.2,
            chunks=[
                {"chunk_id": "c1", "document_id": "AUTH-REQ-002", "text": "Chunk 1"},
                {"chunk_id": "c1", "document_id": "AUTH-REQ-002", "text": "Chunk 1"},
                {"chunk_id": "c2", "document_id": "API-AUTH-001", "text": "Chunk 2"},
            ],
        )

    summary = state.to_dict()
    assert summary["trace_id"] == state.trace_id
    assert summary["evidence_count"] == 2
    assert summary["sources"] == ["AUTH-REQ-002", "API-AUTH-001"]
    assert len(summary["steps"]) == 2
    assert state.trace_id in caplog.text


def test_format_tool_error_includes_trace_id_and_redacts(caplog):
    """Tool errors are logged centrally with trace_id and safe user/agent text."""
    trace_id = "inv-test12345678"
    with caplog.at_level(logging.ERROR, logger="qa_agent"):
        msg = format_tool_error(
            trace_id,
            "get_document",
            RuntimeError("Failed with api_key=sk-supersecretkey123456"),
        )

    assert "get_document" in msg
    assert "sk-supersecretkey123456" not in msg
    assert "[REDACTED]" in msg
    assert trace_id in caplog.text

