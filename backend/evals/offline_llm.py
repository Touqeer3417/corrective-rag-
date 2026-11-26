"""Deterministic, network-free stand-in for an LLM.

Used by the test-suite and by the *offline* RAG evaluation so retrieval, grading
routing, prompt construction and citation plumbing can be regression-tested in CI
without API keys.  It is intentionally simple and clearly NOT a measure of real
generation quality:

* grading   -> lexical overlap between question and chunk
* rewrite   -> returns the question unchanged
* answering -> *extractive*: the sentences of the retrieved context that best
  overlap the question (or the standard "insufficient evidence" message)

Real faithfulness numbers require ``--llm live`` (see evals/README.md).
"""
import html
import json
import re
from typing import Any, Dict, Generator, List, Optional, Tuple

from app.rag.models import BaseLLMProvider
from app.rag.prompts import INSUFFICIENT_EVIDENCE_MESSAGE

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be", "by", "with",
    "what", "which", "who", "whom", "how", "when", "where", "does", "do", "did", "i", "my", "our", "we", "you", "your",
    "it", "its", "this", "that", "these", "those", "at", "as", "from", "can", "will", "should", "much", "many", "any",
    "per", "if", "than", "then", "there", "have", "has", "had", "about", "into", "not", "no",
}
_DOC = re.compile(r'<document\s+([^>]*)>\n?(.*?)\n?</document>', re.S)
_ATTR = re.compile(r'(\w+)="([^"]*)"')


def content_tokens(text: str) -> List[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1]


def parse_documents(prompt: str) -> List[Tuple[Dict[str, str], str]]:
    docs = []
    for attrs, body in _DOC.findall(prompt):
        docs.append(({k: html.unescape(v) for k, v in _ATTR.findall(attrs)}, html.unescape(body)))
    return docs


def parse_question(prompt: str) -> str:
    match = re.search(r"<user_question>\n?(.*?)\n?</user_question>", prompt, re.S)
    return html.unescape(match.group(1)).strip() if match else ""


def overlap(question_tokens: List[str], text: str) -> float:
    if not question_tokens:
        return 0.0
    tokens = set(content_tokens(text))
    return sum(1 for t in set(question_tokens) if t in tokens) / len(set(question_tokens))


def extractive_answer(question: str, docs: List[Tuple[Dict[str, str], str]], min_overlap: float = 0.34) -> str:
    q = content_tokens(question)
    scored = []
    for order, (_, body) in enumerate(docs):
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", body):
            sentence = sentence.strip()
            if len(sentence) > 15:
                scored.append((overlap(q, sentence), order, sentence))
    scored.sort(key=lambda x: (-x[0], x[1]))
    best = [s for s in scored[:2] if s[0] >= min_overlap]
    if not best:
        return INSUFFICIENT_EVIDENCE_MESSAGE
    return " ".join(sentence for _, _, sentence in best)


class ExtractiveLLM(BaseLLMProvider):
    provider_name = "offline"
    model = "extractive-v1"

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def generate(self, system_prompt, user_prompt, temperature=0.1, max_tokens=2048, json_mode=False, stage="generation"):
        self.calls.append({"stage": stage, "system": system_prompt, "user": user_prompt})
        if stage == "grading":
            question = parse_question(user_prompt)
            q = content_tokens(question)
            grades = []
            for i, (_, body) in enumerate(parse_documents(user_prompt)):
                score = round(min(1.0, overlap(q, body) * 1.5), 2)
                grades.append({"doc_index": i, "relevant": score >= 0.45, "score": score, "reason": "lexical overlap"})
            text = json.dumps({"grades": grades, "overall_assessment": "offline", "needs_web_search": not any(g["relevant"] for g in grades)})
        elif stage == "query_transform":
            match = re.search(r"Original question: (.*?)\n", user_prompt)
            text = match.group(1) if match else "company policy"
        else:
            text = extractive_answer(parse_question(user_prompt), parse_documents(user_prompt))
        return {"text": text, "model": self.model, "tokens_used": 0, "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0}

    def generate_stream(self, system_prompt, user_prompt, temperature=0.1, max_tokens=2048, stage="generation", usage_out: Optional[dict] = None) -> Generator[str, None, None]:
        text = self.generate(system_prompt, user_prompt, stage=stage)["text"]
        for word in text.split(" "):
            yield word + " "
