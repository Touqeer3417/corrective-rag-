"""LangGraph CRAG workflow builder and compiler."""
from typing import Callable

from langgraph.graph import StateGraph, END

from app.core.exceptions import BudgetExceededError
from app.core.logging import get_logger
from app.core.metrics import PIPELINE_ERRORS
from app.core.singleton import singleton
from app.rag.state import RAGState
from app.rag.nodes import get_rag_nodes
from app.rag.edges import route_after_retrieval, decide_after_grading

logger = get_logger("rag.graph")


def with_error_handling(node_name: str):
    """Decorator to wrap node execution with error handling."""
    def decorator(func: Callable):
        def wrapper(state: RAGState) -> RAGState:
            try:
                return func(state)
            except BudgetExceededError:
                raise  # a spent budget must stop the whole request, not degrade silently
            except Exception as e:
                logger.error("Node '%s' failed: %s", node_name, type(e).__name__, exc_info=True)
                PIPELINE_ERRORS.labels(stage=node_name, error=type(e).__name__).inc()
                state["error"] = f"{node_name}_error"
                # Graceful degradation: return state as-is
                return state
        return wrapper
    return decorator


class CRAGGraph:
    """Corrective RAG LangGraph state machine."""

    def __init__(self):
        self.nodes = get_rag_nodes()
        self.graph = self._build_graph()
        # PRODUCTION FIX: Build prepare graph for streaming (no generation)
        self.prepare_graph = self._build_prepare_graph()

    def _build_graph(self):
        """Build and compile the full CRAG LangGraph (with generation)."""
        builder = StateGraph(RAGState)

        # Add nodes with error handling
        builder.add_node(
            "retriever",
            with_error_handling("retriever")(self.nodes.retrieve_docs)
        )
        builder.add_node(
            "grade_documents",
            with_error_handling("grade_documents")(self.nodes.grade_documents)
        )
        builder.add_node(
            "transform_query",
            with_error_handling("transform_query")(self.nodes.transform_query)
        )
        builder.add_node(
            "reranker",
            with_error_handling("reranker")(self.nodes.rerank_documents)
        )
        builder.add_node(
            "responder",
            with_error_handling("responder")(self.nodes.generate_answer)
        )

        # Set entry point
        builder.set_entry_point("retriever")

        # Conditional edges from retriever
        builder.add_conditional_edges(
            "retriever",
            route_after_retrieval,
            {
                "grade_documents": "grade_documents",
                "transform_query": "transform_query",
            }
        )

        # Conditional edges from grader
        builder.add_conditional_edges(
            "grade_documents",
            decide_after_grading,
            {
                "reranker": "reranker",
                "transform_query": "transform_query",
                "responder": "responder",
            }
        )

        # Deterministic edges
        builder.add_edge("transform_query", "retriever")  # Corrective loop
        builder.add_edge("reranker", "responder")
        builder.add_edge("responder", END)

        compiled = builder.compile()
        logger.info("CRAG LangGraph compiled successfully")
        return compiled


    def _build_prepare_graph(self):
        """Build graph that runs retrieval/grading/reranking WITHOUT generation."""
        builder = StateGraph(RAGState)

        # Add nodes with error handling (same as full graph, minus responder)
        builder.add_node(
            "retriever",
            with_error_handling("retriever")(self.nodes.retrieve_docs)
        )
        builder.add_node(
            "grade_documents",
            with_error_handling("grade_documents")(self.nodes.grade_documents)
        )
        builder.add_node(
            "transform_query",
            with_error_handling("transform_query")(self.nodes.transform_query)
        )
        builder.add_node(
            "reranker",
            with_error_handling("reranker")(self.nodes.rerank_documents)
        )

        # Set entry point
        builder.set_entry_point("retriever")

        # Conditional edges from retriever (same as full graph)
        builder.add_conditional_edges(
            "retriever",
            route_after_retrieval,
            {
                "grade_documents": "grade_documents",
                "transform_query": "transform_query",
            }
        )

        # Conditional edges from grader
        # "responder" route means "insufficient evidence, skip to answer"
        # In prepare mode, we map it to END — the streaming handler will
        # detect insufficient evidence and stream the fallback message
        builder.add_conditional_edges(
            "grade_documents",
            decide_after_grading,
            {
                "reranker": "reranker",
                "transform_query": "transform_query",
                "responder": END,  # Skip generation in prepare mode
            }
        )

        # Deterministic edges
        builder.add_edge("transform_query", "retriever")  # Corrective loop
        builder.add_edge("reranker", END)

        compiled = builder.compile()
        logger.info("CRAG prepare graph compiled successfully (no generation)")
        return compiled

    def invoke(self, question: str, max_retries: int = 2) -> RAGState:
        """Run the full CRAG pipeline synchronously (blocking chat).

        Args:
            question: User question
            max_retries: Maximum corrective retrieval attempts

        Returns:
            Final RAGState with answer and citations
        """
        initial_state: RAGState = {
            "question": question,
            "original_question": question,
            "documents": [],
            "graded_documents": [],
            "reranked_documents": [],
            "transformed_query": None,
            "retry_count": 0,
            "max_retries": max_retries,
            "retrieval_score": None,
            "relevance_scores": [],
            "grading_metadata": {},
            "answer": None,
            "citations": [],
            "generation_metadata": {},
            "error": None,
        }

        logger.info("Invoking CRAG graph")
        result = self.graph.invoke(initial_state)
        logger.info("CRAG graph completed", extra={"answer_chars": len(result.get("answer", "") or "")})
        return result

    def prepare(self, question: str, max_retries: int = 2) -> RAGState:
        """Run CRAG pipeline up to reranking (excludes LLM generation).

        Use this for streaming: run retrieval/grading/reranking once,
        then stream the answer generation separately via generate_stream().

        Args:
            question: User question
            max_retries: Maximum corrective retrieval attempts

        Returns:
            RAGState with reranked_documents ready for streaming generation.
            Check result['reranked_documents'] and result['retrieval_score']
            to determine if sufficient evidence exists.
        """
        initial_state: RAGState = {
            "question": question,
            "original_question": question,
            "documents": [],
            "graded_documents": [],
            "reranked_documents": [],
            "transformed_query": None,
            "retry_count": 0,
            "max_retries": max_retries,
            "retrieval_score": None,
            "relevance_scores": [],
            "grading_metadata": {},
            "answer": None,
            "citations": [],
            "generation_metadata": {},
            "error": None,
        }

        logger.info("Preparing CRAG context")
        result = self.prepare_graph.invoke(initial_state)
        doc_count = len(result.get("reranked_documents", []))
        score = result.get("retrieval_score", 0) or 0.0
        logger.info(f"CRAG prepare completed. Docs: {doc_count}, score: {score:.3f}")
        return result


@singleton
def get_crag_graph() -> CRAGGraph:
    return CRAGGraph()
