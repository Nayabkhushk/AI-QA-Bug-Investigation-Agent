"""CrewAI investigation tools and factory exports."""

from __future__ import annotations

from typing import List, Optional

from crewai.tools import BaseTool

from app.agent.state import InvestigationState
from app.rag.reranker import DocumentReranker
from app.rag.retrieval import HybridRetriever
from app.tools.get_document import GetDocumentTool
from app.tools.search_bugs import SearchBugsTool
from app.tools.search_knowledge import SearchKnowledgeBaseTool


def create_investigation_tools(
    retriever: HybridRetriever,
    reranker: DocumentReranker,
    state: Optional[InvestigationState] = None,
    max_results: int = 5,
) -> List[BaseTool]:
    """Instantiate the 3 controlled retrieval tools sharing one InvestigationState."""
    return [
        SearchKnowledgeBaseTool(
            retriever=retriever,
            reranker=reranker,
            state=state,
            max_results=max_results,
        ),
        SearchBugsTool(
            retriever=retriever,
            reranker=reranker,
            state=state,
            max_results=max_results,
        ),
        GetDocumentTool(
            retriever=retriever,
            state=state,
        ),
    ]


__all__ = [
    "SearchKnowledgeBaseTool",
    "SearchBugsTool",
    "GetDocumentTool",
    "create_investigation_tools",
]

