"""CrewAI tool for searching historical CallFlow CRM bug reports."""

from __future__ import annotations

from typing import Any, Optional, Type

from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from app.agent.state import InvestigationState
from app.tools._helpers import run_guarded_search


class SearchBugsInput(BaseModel):
    """Input schema for searching historical bug reports."""

    query: str = Field(..., description="Symptoms, error codes, or behavior to match against previous bugs.")
    module: Optional[str] = Field(
        default=None,
        description=(
            "Optional module filter: Authentication, Calls, General, Notifications, "
            "Payments, Reports, Tickets, or Users."
        ),
    )


class SearchBugsTool(BaseTool):
    """Searches previous bug reports using hybrid retrieval and reranking."""

    name: str = "search_bugs"
    description: str = (
        "Search previous CallFlow CRM bug reports to find similar historical issues, "
        "root causes, and related bug IDs (such as BUG-102). Optionally filter by module."
    )
    args_schema: Type[BaseModel] = SearchBugsInput

    retriever: Any
    reranker: Any
    state: Optional[InvestigationState] = None
    max_results: int = 5

    def _run(self, query: str, module: Optional[str] = None) -> str:
        return run_guarded_search(
            tool_name=self.name,
            query=query,
            retriever=self.retriever,
            reranker=self.reranker,
            state=self.state,
            module=module,
            document_type="BugReport",
            max_results=self.max_results,
            empty_message="No matching historical bug reports found for that query.",
        )

