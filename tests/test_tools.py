"""Unit tests for Phase 7 Step 2: CrewAI retrieval tools and shared guardrails."""

from unittest.mock import MagicMock

from app.agent.state import InvestigationState
from app.tools import (
    GetDocumentTool,
    SearchBugsTool,
    SearchKnowledgeBaseTool,
    create_investigation_tools,
)


def _make_mock_retriever_and_reranker():
    retriever = MagicMock()
    reranker = MagicMock()
    retriever.vector_store = MagicMock()
    retriever.vector_store.metadata = [
        {"document_id": "BUG-102", "module": "Authentication", "document_type": "BugReport"},
        {"document_id": "AUTH-REQ-002", "module": "Authentication", "document_type": "Requirement"},
    ]
    return retriever, reranker


def test_search_knowledge_base_excludes_bugs_by_default():
    """search_knowledge_base filters out BugReport chunks when document_type is omitted."""
    retriever, reranker = _make_mock_retriever_and_reranker()
    retriever.retrieve.return_value = [
        {
            "chunk_id": "BUG-102_c0",
            "document_id": "BUG-102",
            "document_type": "BugReport",
            "module": "Authentication",
            "title": "Old Bug",
            "text": "Bug text",
        },
        {
            "chunk_id": "AUTH-REQ-002_c0",
            "document_id": "AUTH-REQ-002",
            "document_type": "Requirement",
            "module": "Authentication",
            "title": "Password Reset Requirement",
            "text": "Resetting password must invalidate active sessions.",
        },
    ]
    reranker.rerank.side_effect = lambda query, documents, **kwargs: [
        {**d, "rerank_score": 4.25} for d in documents
    ]

    state = InvestigationState(query="password reset login failure")
    tool = SearchKnowledgeBaseTool(retriever=retriever, reranker=reranker, state=state)

    output = tool.run(query="password reset session invalidation", module="Authentication")

    assert "AUTH-REQ-002" in output
    assert "BUG-102" not in output
    assert state.tool_calls_made == 1
    assert state.cited_sources == ["AUTH-REQ-002"]
    reranker_passed_docs = reranker.rerank.call_args.kwargs["documents"]
    assert all(d["document_type"] != "BugReport" for d in reranker_passed_docs)


def test_search_bugs_forces_bug_report_filter():
    """search_bugs always passes document_type='BugReport' to HybridRetriever."""
    retriever, reranker = _make_mock_retriever_and_reranker()
    retriever.retrieve.return_value = [
        {
            "chunk_id": "BUG-102_c0",
            "document_id": "BUG-102",
            "document_type": "BugReport",
            "module": "Authentication",
            "title": "Session remains active after reset",
            "text": "Users could not log in properly after password reset.",
        }
    ]
    reranker.rerank.side_effect = lambda query, documents, **kwargs: [
        {**d, "rerank_score": 5.1} for d in documents
    ]

    state = InvestigationState(query="login fails after reset")
    tool = SearchBugsTool(retriever=retriever, reranker=reranker, state=state)

    output = tool.run(query="password reset", module="Authentication")

    retriever.retrieve.assert_called_once_with(
        query="password reset",
        top_k=15,
        module="Authentication",
        document_type="BugReport",
    )
    assert "BUG-102" in output
    assert "5.1" in output
    assert state.cited_sources == ["BUG-102"]


def test_get_document_exact_and_case_insensitive_lookup():
    """get_document fetches full content and falls back to case-insensitive ID match."""
    retriever, _ = _make_mock_retriever_and_reranker()

    def fake_get_doc(doc_id):
        if doc_id == "BUG-102":
            return {
                "document_id": "BUG-102",
                "title": "Session Invalidation Bug",
                "document_type": "BugReport",
                "module": "Authentication",
                "priority": "High",
                "status": "Resolved",
                "tags_str": "auth, session",
                "content": "Full bug report details here.",
            }
        return None

    retriever.vector_store.get_document_by_id.side_effect = fake_get_doc
    state = InvestigationState(query="check bug 102")
    tool = GetDocumentTool(retriever=retriever, state=state)

    output = tool.run(document_id="bug-102")

    assert "Document ID: BUG-102" in output
    assert "Full bug report details here." in output
    assert state.tool_calls_made == 1
    assert state.cited_sources == ["BUG-102"]


def test_get_document_not_found_and_empty_input():
    """get_document handles missing IDs and empty inputs gracefully."""
    retriever, _ = _make_mock_retriever_and_reranker()
    retriever.vector_store.get_document_by_id.return_value = None
    state = InvestigationState(query="missing doc")
    tool = GetDocumentTool(retriever=retriever, state=state)

    missing_out = tool.run(document_id="NONEXISTENT-999")
    assert "was not found" in missing_out
    assert state.tool_calls_made == 1

    empty_out = tool.run(document_id="   ")
    assert "must not be empty" in empty_out
    assert state.tool_calls_made == 1


def test_tool_failure_handled_gracefully_without_crashing():
    """Exceptions inside retrieval/reranking return a safe error string and log trace."""
    retriever, reranker = _make_mock_retriever_and_reranker()
    retriever.retrieve.side_effect = RuntimeError("FAISS index read failed")

    state = InvestigationState(query="payment timeout")
    tool = SearchKnowledgeBaseTool(retriever=retriever, reranker=reranker, state=state)

    output = tool.run(query="payment timeout")

    assert "encountered an error" in output
    assert "FAISS index read failed" in output
    assert state.tool_calls_made == 1
    assert state.steps[-1].status == "error"


def test_shared_budget_and_duplicate_guard_across_tools():
    """create_investigation_tools shares a single 5-call budget and duplicate guard."""
    retriever, reranker = _make_mock_retriever_and_reranker()
    retriever.retrieve.return_value = []
    reranker.rerank.return_value = []
    retriever.vector_store.get_document_by_id.return_value = None

    state = InvestigationState(query="shared budget check", max_tool_calls=5)
    kb_tool, bugs_tool, doc_tool = create_investigation_tools(
        retriever=retriever,
        reranker=reranker,
        state=state,
    )

    # Call 1 + duplicate call (should be blocked, not consume budget)
    kb_tool.run(query="session timeout")
    dup_out = kb_tool.run(query="  Session   Timeout ")
    assert "Duplicate call" in dup_out
    assert state.tool_calls_made == 1
    assert state.blocked_calls == 1

    # Remaining 4 calls across tools
    bugs_tool.run(query="session timeout")
    bugs_tool.run(query="token expired")
    doc_tool.run(document_id="AUTH-REQ-002")
    kb_tool.run(query="password reset")
    assert state.tool_calls_made == 5

    # 6th call should hit the global cap
    limit_out = doc_tool.run(document_id="BUG-102")
    assert "limit reached" in limit_out.lower()
    assert state.tool_calls_made == 5
    assert state.blocked_calls == 2

