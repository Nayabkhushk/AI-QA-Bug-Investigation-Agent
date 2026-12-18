"""CrewAI tool for searching CallFlow CRM requirements, API docs, test cases, and QA guidelines."""

from __future__ import annotations

from typing import Any, Optional, Type

from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from app.agent.state import InvestigationState
from app.tools._helpers import run_guarded_search


class SearchKnowledgeInput(BaseModel):
    """Input schema for searching the CallFlow CRM knowledge base."""

    query: str = Field(..., description="Keywords or description of the feature, error, or flow to search.")
    module: Optional[str] = Field(
        default=None,
        description=(
            "Optional module filter: Authentication, Calls, General, Notifications, "
            "Payments, Reports, Tickets, or Users."
        ),
    )
    document_type: Optional[str] = Field(
        default=None,
        description=(
            "Optional document type filter: Requirement, ApiDocumentation, "
            "TestCase, or QaGuideline."
        ),
    )


class SearchKnowledgeBaseTool(BaseTool):
    """Searches requirements, API docs, test cases, and QA guidelines."""

    name: str = "search_knowledge_base"
    description: str = (
        "Search CallFlow CRM requirements, API documentation, test cases, and QA guidelines. "
        "Use this to verify expected system behavior, API contracts, and test coverage. "
        "Optionally filter by module or document_type."
    )
    args_schema: Type[BaseModel] = SearchKnowledgeInput

    retriever: Any
    reranker: Any
    state: Optional[InvestigationState] = None
    max_results: int = 5

    def _run(
        self,
        query: str,
        module: Optional[str] = None,
        document_type: Optional[str] = None,
    ) -> str:
        return run_guarded_search(
            tool_name=self.name,
            query=query,
            retriever=self.retriever,
            reranker=self.reranker,
            state=self.state,
            module=module,
            document_type=document_type,
            exclude_document_types={"BugReport"},
            max_results=self.max_results,
            empty_message="No matching knowledge base documentation found for that query.",
        )

