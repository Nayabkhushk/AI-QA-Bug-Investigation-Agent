"""Unit tests for Phase 7 Step 3: QABugInvestigationAgent and CrewAI LLM configuration."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.agent.agent import QABugInvestigationAgent, build_crewai_llm
from app.agent.config import LLMConfig


def _make_agent(retriever=None, reranker=None, max_tool_calls=5):
    retriever = retriever or MagicMock()
    reranker = reranker or MagicMock()
    config = LLMConfig(
        provider="gemini",
        api_key="test_mock_key_123",
        model="gemini-3.8-flash",
        temperature=0.1,
        max_output_tokens=2048,
        max_input_tokens=8000,
        frequency_penalty=0.0,
        max_tool_calls=max_tool_calls,
    )
    return QABugInvestigationAgent(
        retriever=retriever,
        reranker=reranker,
        config=config,
        llm=MagicMock(),
        max_tool_calls=max_tool_calls,
    )


def test_build_crewai_llm_prefixes_gemini_and_requires_key():
    """build_crewai_llm adds 'gemini/' prefix and rejects empty Gemini API keys."""
    bad_cfg = LLMConfig(provider="gemini", api_key="", model="gemini-3.8-flash")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        build_crewai_llm(bad_cfg)

    good_cfg = LLMConfig(
        provider="gemini",
        api_key="fake_key",
        model="gemini-3.8-flash",
        temperature=0.1,
        max_output_tokens=1024,
    )
    with patch("app.agent.agent.LLM") as mock_llm_cls:
        build_crewai_llm(good_cfg)
        mock_llm_cls.assert_called_once_with(
            model="gemini/gemini-3.8-flash",
            api_key="fake_key",
            temperature=0.1,
            max_tokens=1024,
        )


def test_empty_bug_report_returns_fallback_with_trace():
    """Empty input returns insufficient-evidence fallback without invoking Crew."""
    qa_agent = _make_agent()
    result = qa_agent.investigate("   ")

    assert result["trace_id"].startswith("inv-")
    assert result["is_fallback"] is True
    assert "INSUFFICIENT EVIDENCE" in result["response"]
    assert result["tool_calls_made"] == 0
    assert result["sources"] == []
    assert len(result["steps"]) == 2


def test_grounding_guard_blocks_ungrounded_llm_output():
    """If no evidence chunks were retrieved by tools, force insufficient-evidence fallback."""
    qa_agent = _make_agent()
    mock_output = SimpleNamespace(
        raw="BUG ANALYSIS\n\nPossible Cause: Fabricated guess\nSources: FAKE-999",
        token_usage={"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
    )

    with patch("app.agent.agent.Agent") as mock_agent_cls, patch(
        "app.agent.agent.Task"
    ), patch("app.agent.agent.Crew") as mock_crew_cls:
        mock_crew_cls.return_value.kickoff.return_value = mock_output
        result = qa_agent.investigate("Unknown error in nonexistent module")

    assert mock_agent_cls.called
    assert result["is_fallback"] is True
    assert "INSUFFICIENT EVIDENCE" in result["response"]
    assert result["sources"] == []
    assert result["chunks_used"] == 0


def test_successful_agent_investigation_tracks_tools_sources_and_cost():
    """Successful CrewAI run configures 3 tools, runs them, and reports sources & metrics."""
    retriever = MagicMock()
    retriever.retrieve.return_value = [
        {
            "chunk_id": "BUG-102_c0",
            "document_id": "BUG-102",
            "document_type": "BugReport",
            "module": "Authentication",
            "title": "Reset Session Bug",
            "text": "Old tokens stayed valid after password reset.",
        }
    ]
    reranker = MagicMock()
    reranker.rerank.side_effect = lambda query, documents, **kwargs: [
        {**d, "rerank_score": 4.9} for d in documents
    ]

    qa_agent = _make_agent(retriever=retriever, reranker=reranker, max_tool_calls=5)

    def fake_crew_init(*, agents, tasks, verbose):
        # Simulate CrewAI invoking the search_bugs tool during execution
        agent_instance = agents[0]
        bugs_tool = next(t for t in agent_instance.tools if t.name == "search_bugs")
        bugs_tool.run(query="login fails after password reset", module="Authentication")
        crew_mock = MagicMock()
        crew_mock.kickoff.return_value = SimpleNamespace(
            raw=(
                "BUG ANALYSIS\n\nLikely Module: Authentication\n\n"
                "Similar Issues:\nBUG-102\n\nSources:\nBUG-102"
            ),
            token_usage={"prompt_tokens": 500, "completion_tokens": 120, "total_tokens": 620},
        )
        return crew_mock

    with patch("app.agent.agent.Agent") as mock_agent_cls, patch(
        "app.agent.agent.Task"
    ), patch("app.agent.agent.Crew", side_effect=fake_crew_init):
        # Return a lightweight object holding the passed tools so fake_crew_init can run one
        mock_agent_cls.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)
        result = qa_agent.investigate("Login fails after password reset")

    agent_kwargs = mock_agent_cls.call_args.kwargs
    tool_names = [t.name for t in agent_kwargs["tools"]]
    assert tool_names == ["search_knowledge_base", "search_bugs", "get_document"]
    assert agent_kwargs["allow_delegation"] is False

    assert result["is_fallback"] is False
    assert "BUG-102" in result["sources"]
    assert result["chunks_used"] == 1
    assert result["tool_calls_made"] == 1
    assert result["metrics"]["tokens"]["input_tokens"] == 500
    assert result["metrics"]["tokens"]["output_tokens"] == 120
    assert result["metrics"]["estimated_cost_usd"] > 0.0


def test_agent_error_is_caught_sanitized_and_logged():
    """CrewAI runtime failures return a safe error response and redact secrets."""
    qa_agent = _make_agent()

    with patch("app.agent.agent.Agent"), patch("app.agent.agent.Task"), patch(
        "app.agent.agent.Crew"
    ) as mock_crew_cls:
        mock_crew_cls.return_value.kickoff.side_effect = RuntimeError(
            "Provider error api_key=AIzaSySecretKeyValue1234567890"
        )
        result = qa_agent.investigate("Login fails")

    assert result["is_fallback"] is True
    assert "error" in result
    assert "AIzaSySecretKeyValue" not in result["response"]
    assert "[REDACTED]" in result["response"]
    assert any(step["step_type"] == "agent_error" for step in result["steps"])

