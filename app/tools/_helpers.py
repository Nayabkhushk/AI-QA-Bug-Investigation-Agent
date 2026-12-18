"""Shared helpers for guarded CrewAI retrieval tools."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Set

from app.agent.state import InvestigationState, format_tool_error
from app.rag.reranker import DocumentReranker
from app.rag.retrieval import HybridRetriever


def format_chunks_for_agent(
    chunks: List[Dict[str, Any]],
    empty_message: str = "No matching documents found in the knowledge base.",
) -> str:
    """Format retrieved chunks cleanly with IDs, metadata, and scores."""
    if not chunks:
        return empty_message

    lines: List[str] = [f"Found {len(chunks)} relevant excerpt(s):"]
    for idx, chunk in enumerate(chunks, start=1):
        doc_id = chunk.get("document_id") or chunk.get("doc_id") or "UNKNOWN"
        doc_type = chunk.get("document_type", "Unknown")
        module = chunk.get("module", "General")
        title = chunk.get("title", doc_id)
        score = chunk.get("rerank_score", chunk.get("hybrid_score", 0.0))
        text = str(chunk.get("text") or chunk.get("content") or "").strip()

        lines.append(
            f"\n[{idx}] Document ID: {doc_id} | Type: {doc_type} | "
            f"Module: {module} | Title: {title} | Relevance Score: {score}"
        )
        lines.append(text)

    return "\n".join(lines)


def run_guarded_search(
    *,
    tool_name: str,
    query: str,
    retriever: HybridRetriever,
    reranker: DocumentReranker,
    state: Optional[InvestigationState] = None,
    module: Optional[str] = None,
    document_type: Optional[str] = None,
    exclude_document_types: Optional[Set[str]] = None,
    candidate_top_k: int = 15,
    max_results: int = 5,
    min_score: float = -10.0,
    max_chunks_per_doc: int = 2,
    empty_message: str = "No matching documents found.",
) -> str:
    """Execute hybrid retrieval + reranking with call guards and trace logging."""
    clean_query = (query or "").strip()
    if not clean_query:
        return f"Invalid input for '{tool_name}': search query must not be empty."

    clean_module = module.strip() if isinstance(module, str) and module.strip() else None
    clean_doc_type = (
        document_type.strip()
        if isinstance(document_type, str) and document_type.strip()
        else None
    )

    call_args: Dict[str, Any] = {"query": clean_query}
    if clean_module:
        call_args["module"] = clean_module
    if clean_doc_type:
        call_args["document_type"] = clean_doc_type

    if state is not None:
        allowed, reason = state.can_execute_tool(tool_name, call_args)
        if not allowed:
            return reason

    trace_id = state.trace_id if state is not None else "no-trace"
    start = time.perf_counter()

    try:
        raw_results = retriever.retrieve(
            query=clean_query,
            top_k=candidate_top_k,
            module=clean_module,
            document_type=clean_doc_type,
        )

        if exclude_document_types and clean_doc_type is None:
            raw_results = [
                item
                for item in raw_results
                if item.get("document_type") not in exclude_document_types
            ]

        reranked = reranker.rerank(
            query=clean_query,
            documents=raw_results,
            top_k=max_results,
            min_score=min_score,
            max_chunks_per_doc=max_chunks_per_doc,
        )

        duration_ms = (time.perf_counter() - start) * 1000.0
        if state is not None:
            state.record_tool_call(
                tool_name=tool_name,
                args=call_args,
                duration_ms=duration_ms,
                status="success",
                message=f"Returned {len(reranked)} reranked chunk(s)",
                chunks=reranked,
            )

        return format_chunks_for_agent(reranked, empty_message=empty_message)

    except Exception as exc:
        duration_ms = (time.perf_counter() - start) * 1000.0
        if state is not None:
            state.record_tool_call(
                tool_name=tool_name,
                args=call_args,
                duration_ms=duration_ms,
                status="error",
                message=str(exc),
            )
        return format_tool_error(trace_id, tool_name, exc)

