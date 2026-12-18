"""CrewAI tool for retrieving a complete document by its document ID."""

from __future__ import annotations

import time
from typing import Any, Optional, Type

from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from app.agent.state import InvestigationState, format_tool_error


class GetDocumentInput(BaseModel):
    """Input schema for retrieving a full document by ID."""

    document_id: str = Field(
        ...,
        description="Exact document ID to retrieve (e.g., AUTH-REQ-002, BUG-102, TC-AUTH-014).",
    )


class GetDocumentTool(BaseTool):
    """Retrieves the full reassembled content and metadata of a document by ID."""

    name: str = "get_document"
    description: str = (
        "Retrieve the full content and metadata of a specific CallFlow CRM document "
        "by its document ID (for example: AUTH-REQ-002, API-AUTH-001, BUG-102, TC-AUTH-014). "
        "Use this when a search snippet is incomplete and you need the entire document."
    )
    args_schema: Type[BaseModel] = GetDocumentInput

    retriever: Any
    state: Optional[InvestigationState] = None

    def _lookup_document(self, doc_id: str) -> Optional[dict]:
        vector_store = self.retriever.vector_store
        doc = vector_store.get_document_by_id(doc_id)
        if doc is not None:
            return doc

        # Fallback: case-insensitive match on stored document_id values
        target_lower = doc_id.lower()
        for meta in vector_store.metadata:
            stored_id = str(meta.get("document_id", ""))
            if stored_id.lower() == target_lower:
                return vector_store.get_document_by_id(stored_id)
        return None

    def _run(self, document_id: str) -> str:
        clean_id = (document_id or "").strip()
        if not clean_id:
            return "Invalid input for 'get_document': document_id must not be empty."

        call_args = {"document_id": clean_id}
        if self.state is not None:
            allowed, reason = self.state.can_execute_tool(self.name, call_args)
            if not allowed:
                return reason

        trace_id = self.state.trace_id if self.state is not None else "no-trace"
        start = time.perf_counter()

        try:
            doc = self._lookup_document(clean_id)
            duration_ms = (time.perf_counter() - start) * 1000.0

            if doc is None:
                if self.state is not None:
                    self.state.record_tool_call(
                        tool_name=self.name,
                        args=call_args,
                        duration_ms=duration_ms,
                        status="success",
                        message=f"Document '{clean_id}' not found",
                    )
                return f"Document '{clean_id}' was not found in the knowledge base."

            evidence_record = {
                "chunk_id": f"{doc['document_id']}_full",
                "document_id": doc["document_id"],
                "title": doc.get("title", doc["document_id"]),
                "document_type": doc.get("document_type", "General"),
                "module": doc.get("module", "General"),
                "text": doc.get("content", ""),
            }

            if self.state is not None:
                self.state.record_tool_call(
                    tool_name=self.name,
                    args=call_args,
                    duration_ms=duration_ms,
                    status="success",
                    message=f"Retrieved full document '{doc['document_id']}'",
                    chunks=[evidence_record],
                )

            return (
                f"Document ID: {doc['document_id']}\n"
                f"Title: {doc.get('title', '')}\n"
                f"Type: {doc.get('document_type', '')} | "
                f"Module: {doc.get('module', '')} | "
                f"Priority: {doc.get('priority', '')} | "
                f"Status: {doc.get('status', '')}\n"
                f"Tags: {doc.get('tags_str', '')}\n\n"
                f"{doc.get('content', '')}"
            )

        except Exception as exc:
            duration_ms = (time.perf_counter() - start) * 1000.0
            if self.state is not None:
                self.state.record_tool_call(
                    tool_name=self.name,
                    args=call_args,
                    duration_ms=duration_ms,
                    status="error",
                    message=str(exc),
                )
            return format_tool_error(trace_id, self.name, exc)

