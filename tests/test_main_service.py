"""Integration tests for Phase 7 Step 4: BugInvestigationService agent and direct modes."""

from unittest.mock import MagicMock, patch

from app.agent.llm_client import InvestigationResult, LLMMetrics
from app.main import BugInvestigationService


def test_service_defaults_to_crewai_agent_mode():
    """BugInvestigationService.investigate() routes to QABugInvestigationAgent by default."""
    mock_agent = MagicMock()
    mock_agent.investigate.return_value = {
        "trace_id": "inv-abc123def456",
        "query": "Login fails after password reset",
        "response": "BUG ANALYSIS\n\nSources: BUG-102",
        "is_fallback": False,
        "sources": ["BUG-102"],
        "chunks_used": 1,
        "tool_calls_made": 1,
        "blocked_calls": 0,
        "steps": [],
        "metrics": {
            "total_pipeline_latency_ms": 42.0,
            "tokens": {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
            "estimated_cost_usd": 0.00002,
        },
    }

    with patch("app.main.HybridRetriever"), patch("app.main.DocumentReranker"), patch(
        "app.main.get_llm_client"
    ), patch("app.main.QABugInvestigationAgent", return_value=mock_agent):
        service = BugInvestigationService()
        result = service.investigate("Login fails after password reset")

    mock_agent.investigate.assert_called_once_with("Login fails after password reset")
    assert result["trace_id"] == "inv-abc123def456"
    assert result["tool_calls_made"] == 1


def test_service_direct_mode_preserves_phase6_pipeline():
    """BugInvestigationService supports use_agent=False for Phase 6 direct RAG->LLM mode."""
    retriever = MagicMock()
    retriever.retrieve.return_value = [{"chunk_id": "c1", "document_id": "AUTH-REQ-002"}]
    retriever.last_retrieval_metrics = {"total_latency_ms": 12.0}

    reranker = MagicMock()
    reranker.rerank.return_value = [{"chunk_id": "c1", "document_id": "AUTH-REQ-002"}]
    reranker.last_rerank_metrics = {"rerank_latency_ms": 8.0}

    llm_client = MagicMock()
    llm_client.generate_investigation.return_value = InvestigationResult(
        response_text="BUG ANALYSIS\n\nSources: AUTH-REQ-002",
        is_fallback=False,
        sources=["AUTH-REQ-002"],
        metrics=LLMMetrics(
            input_tokens=80,
            output_tokens=30,
            total_tokens=110,
            latency_ms=25.0,
            estimated_cost_usd=0.000015,
        ),
        chunks_used=1,
    )

    with patch("app.main.HybridRetriever", return_value=retriever), patch(
        "app.main.DocumentReranker", return_value=reranker
    ), patch("app.main.get_llm_client", return_value=llm_client), patch(
        "app.main.QABugInvestigationAgent"
    ):
        service = BugInvestigationService(use_agent=False)
        result = service.investigate("Login fails after password reset")

    assert result["trace_id"].startswith("inv-")
    assert result["sources"] == ["AUTH-REQ-002"]
    assert result["metrics"]["total_pipeline_latency_ms"] == 45.0
    assert result["metrics"]["llm_latency_ms"] == 25.0

