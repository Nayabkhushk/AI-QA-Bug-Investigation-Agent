"""End-to-end investigation pipeline connecting Hybrid Retrieval, Reranking, Grounded LLM, and CrewAI Agent."""

import argparse
import sys
from typing import Any, Dict, Optional

from app.agent import (
    InvestigationResult,
    QABugInvestigationAgent,
    generate_trace_id,
    get_llm_client,
    get_trace_logger,
)
from app.rag.reranker import DocumentReranker
from app.rag.retrieval import HybridRetriever

logger = get_trace_logger(__name__)


class BugInvestigationService:
    """Orchestrates CrewAI Agent investigation (Phase 7) or direct RAG -> LLM (Phase 6)."""

    def __init__(
        self,
        index_dir: str = "./faiss_index",
        max_rerank_docs: int = 5,
        max_chunks_per_doc: int = 2,
        min_rerank_score: float = -10.0,
        use_agent: bool = True,
        max_tool_calls: Optional[int] = None,
        verbose: bool = False,
    ):
        self.retriever = HybridRetriever(index_dir=index_dir)
        self.reranker = DocumentReranker()
        self.max_rerank_docs = max_rerank_docs
        self.max_chunks_per_doc = max_chunks_per_doc
        self.min_rerank_score = min_rerank_score
        self.use_agent = use_agent
        self.llm_client = get_llm_client()
        self.agent = QABugInvestigationAgent(
            retriever=self.retriever,
            reranker=self.reranker,
            max_tool_calls=max_tool_calls,
            max_results_per_tool=self.max_rerank_docs,
            verbose=verbose,
        )

    def investigate(
        self,
        bug_report: str,
        use_agent: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Run investigation using CrewAI agent mode (default) or direct RAG mode."""
        run_agent = self.use_agent if use_agent is None else use_agent
        if run_agent:
            return self.investigate_with_agent(bug_report)
        return self.investigate_direct(bug_report)

    def investigate_with_agent(self, bug_report: str) -> Dict[str, Any]:
        """Run Phase 7 controlled CrewAI agent investigation with trace logging."""
        return self.agent.investigate(bug_report)

    def investigate_direct(self, bug_report: str) -> Dict[str, Any]:
        """Run Phase 6 direct pipeline: Hybrid Retrieval -> Reranking -> Grounded LLM."""
        trace_id = generate_trace_id()
        logger.info(
            f"[trace_id={trace_id}] Starting direct investigation for bug report: '{bug_report}'"
        )

        # Step 1: Hybrid Retrieval (FAISS + BM25)
        raw_results = self.retriever.retrieve(
            query=bug_report,
            top_k=15,
            alpha=0.5,
        )
        retrieval_meta = self.retriever.last_retrieval_metrics

        # Step 2: Cross-Encoder Reranking
        reranked_results = self.reranker.rerank(
            query=bug_report,
            documents=raw_results,
            top_k=self.max_rerank_docs,
            min_score=self.min_rerank_score,
            max_chunks_per_doc=self.max_chunks_per_doc,
        )
        rerank_meta = self.reranker.last_rerank_metrics

        # Step 3: Grounded LLM Investigation Generation
        investigation: InvestigationResult = self.llm_client.generate_investigation(
            query=bug_report,
            retrieved_chunks=reranked_results,
        )

        total_latency_ms = (
            retrieval_meta.get("total_latency_ms", 0.0)
            + rerank_meta.get("rerank_latency_ms", 0.0)
            + investigation.metrics.latency_ms
        )

        return {
            "trace_id": trace_id,
            "query": bug_report,
            "response": investigation.response_text,
            "is_fallback": investigation.is_fallback,
            "sources": investigation.sources,
            "chunks_used": investigation.chunks_used,
            "metrics": {
                "retrieval_latency_ms": retrieval_meta,
                "rerank_latency_ms": rerank_meta.get("rerank_latency_ms", 0.0),
                "llm_latency_ms": investigation.metrics.latency_ms,
                "total_pipeline_latency_ms": round(total_latency_ms, 2),
                "tokens": {
                    "input_tokens": investigation.metrics.input_tokens,
                    "output_tokens": investigation.metrics.output_tokens,
                    "total_tokens": investigation.metrics.total_tokens,
                },
                "estimated_cost_usd": investigation.metrics.estimated_cost_usd,
            },
        }


def main():
    parser = argparse.ArgumentParser(
        description="AI QA & Bug Investigation Agent CLI"
    )
    parser.add_argument(
        "query",
        nargs="*",
        help="Bug report description to investigate.",
    )
    parser.add_argument(
        "--direct",
        action="store_true",
        help="Run Phase 6 direct RAG->LLM pipeline instead of Phase 7 CrewAI agent.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose CrewAI agent output.",
    )
    args = parser.parse_args()

    query = (
        " ".join(args.query).strip()
        if args.query
        else "Login fails after password reset for some users."
    )
    use_agent = not args.direct

    print("=" * 70)
    print(f"AI QA & BUG INVESTIGATION AGENT — {'PHASE 7 (CREWAI)' if use_agent else 'PHASE 6 (DIRECT)'}")
    print("=" * 70)
    print(f"Query: {query}\n")

    try:
        service = BugInvestigationService(use_agent=use_agent, verbose=args.verbose)
        result = service.investigate(query)

        print("\n" + "=" * 70)
        print("INVESTIGATION RESPONSE:")
        print("=" * 70)
        print(result["response"])
        print("\n" + "-" * 70)
        print("PIPELINE OBSERVABILITY & METRICS:")
        print("-" * 70)
        m = result["metrics"]
        print(f"Trace ID: {result.get('trace_id', 'N/A')}")
        if "tool_calls_made" in result:
            print(
                f"Tool Calls: {result['tool_calls_made']} "
                f"(Blocked: {result.get('blocked_calls', 0)})"
            )
        print(f"Retrieved Chunks Used: {result['chunks_used']}")
        print(f"Sources: {', '.join(result['sources']) if result['sources'] else 'None'}")
        if "llm_latency_ms" in m:
            print(f"LLM Latency: {m['llm_latency_ms']:.2f} ms")
        print(f"Total Pipeline Latency: {m['total_pipeline_latency_ms']:.2f} ms")
        print(
            f"Tokens: Input={m['tokens']['input_tokens']} | "
            f"Output={m['tokens']['output_tokens']} | "
            f"Total={m['tokens']['total_tokens']}"
        )
        print(f"Estimated Cost: ${m['estimated_cost_usd']:.6f} USD")
        print("=" * 70)

    except Exception as e:
        print(f"Error during investigation: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
