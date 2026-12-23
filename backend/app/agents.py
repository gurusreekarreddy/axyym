"""Seven LangGraph agent node functions with scoped reads/writes.

Strategy (locked): try the assigned LLM for proposals, but every agent
falls back to a deterministic template/heuristic if the provider call
fails, times out, or returns invalid structured output. Numbers are
never produced by an LLM — Experiment/Critic results come from
``sandbox`` (pandas/SciPy/statsmodels) and ``auditor`` gates.
"""

import asyncio
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import models as model_mod
from .auditor import (
    check_causal_verb,
    check_confounder_sensitivity,
    compute_bh_fdr,
    compute_bonferroni,
    hash_test_spec,
    lock_preregistration,
    null_result_terminal,
    tier_downgrade_if_changed,
    verify_entailment,
)
from .db import SessionLocal, get_latest_artifact, save_artifact
from .sandbox import run_descriptive_stats, run_ols
from .schemas import (
    CriticOutput,
    DataOutput,
    ExperimentOutput,
    HypothesisOutput,
    LiteratureOutput,
    ReportOutput,
    ResearchLeadOutput,
)

logger = logging.getLogger(__name__)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def os_get(key: str, default: str) -> str:
    return os.getenv(key, default)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def detect_variables(
    columns: List[str],
    numeric_columns: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """Pick (dependent, independent) column names, preserving original case."""
    if not columns:
        return "", ""
    by_lower = {c.lower(): c for c in columns}

    dependent_priority = [
        "recovery_days", "exam_score", "score", "outcome", "yield",
        "sales", "price", "income", "target", "y",
    ]
    independent_priority = [
        "treatment", "studytime", "study_hours", "studyhours", "age", "x",
    ]

    numeric = numeric_columns or [
        c for c in columns
    ]

    dependent = None
    for name in dependent_priority:
        if name in by_lower:
            dependent = by_lower[name]
            break
    if dependent is None:
        dependent = numeric[-1] if numeric else columns[-1]

    independent = None
    for name in independent_priority:
        cand = by_lower.get(name)
        if cand and cand != dependent:
            independent = cand
            break
    if independent is None:
        for cand in numeric:
            if cand != dependent:
                independent = cand
                break
    if independent is None:
        independent = columns[0] if columns[0] != dependent else columns[-1]

    return dependent, independent


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content or "")


def _truncate_words(text: str, max_chars: int) -> str:
    """Truncate ``text`` to at most ``max_chars`` characters, breaking on a
    word boundary so we never cut mid-word (avoids "...and gated att")."""
    if len(text) <= max_chars:
        return text
    cut = text.rfind(" ", 0, max_chars)
    if cut <= 0:
        return text[:max_chars]
    return text[:cut] + "…"


async def _try_llm_json(
    provider: str,
    model: str,
    prompt: str,
    schema_cls,
    timeout: int = 30,
    groq_fallback_model: str | None = None,
):
    """Best-effort structured LLM call. Returns dict or None on any failure.

    Retries once on any failure (provider 503s are intermittent
    per-request on free/preview endpoints, and one-off JSON/schema
    hiccups are common) before the caller falls back deterministically.

    If ``groq_fallback_model`` is set and the primary provider exhausts
    its chain (e.g. Gemini 503/429), one Groq call is attempted with that
    model before giving up — keeping Lead/Hypothesis live when Gemini is
    rate-limited.
    """
    last_exc = None
    for attempt in range(2):
        try:
            llm = model_mod.get_llm(model_id=model, provider=provider)
            response = await asyncio.wait_for(
                asyncio.to_thread(llm.invoke, prompt), timeout=timeout
            )
            text = _extract_text(getattr(response, "content", response))
            start, end = text.find("{"), text.rfind("}")
            if start == -1 or end == -1:
                raise ValueError("no JSON object in LLM response")
            data = json.loads(text[start : end + 1])
            return schema_cls(**data).model_dump()
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                print(
                    f"[AXYYM] WARNING: LLM {provider}/{model} attempt 1 failed ({str(exc)[:160]}) — retrying once.",
                    flush=True,
                )
                await asyncio.sleep(3)

    # Groq rescue: primary provider exhausted, try Groq once
    if groq_fallback_model and model_mod.groq_llm_available():
        try:
            groq_llm = model_mod.get_llm(model_id=groq_fallback_model, provider="groq")
            response = await asyncio.wait_for(
                asyncio.to_thread(groq_llm.invoke, prompt), timeout=timeout
            )
            text = _extract_text(getattr(response, "content", response))
            start, end = text.find("{"), text.rfind("}")
            if start == -1 or end == -1:
                raise ValueError("no JSON object in Groq response")
            data = json.loads(text[start : end + 1])
            return schema_cls(**data).model_dump()
        except Exception as exc:
            last_exc = exc
            print(
                f"[AXYYM] WARNING: Groq fallback {groq_fallback_model} failed ({str(exc)[:160]}) — deterministic offline fallback in use.",
                flush=True,
            )

    # Never fail silently: log it, then the caller falls back deterministically
    logger.warning(
        "LLM call failed (%s/%s) after retry: %s — using deterministic offline fallback",
        provider, model, str(last_exc)[:240],
    )
    print(
        f"[AXYYM] WARNING: LLM {provider}/{model} failed after retry ({str(last_exc)[:160]}) — deterministic offline fallback in use.",
        flush=True,
    )
    return None


def _fmt(value: Any, digits: int = 3) -> str:
    try:
        return f"{float(value):.{digits}g}"
    except Exception:
        return str(value)


_CLAIM_KEYWORDS = (
    "effect", "increase", "decrease", "reduce", "improve", "show", "found",
    "demonstrat", "significant", "associated", "result", "conclude", "%",
)


def extract_topic_terms(text: str, limit: int = 6) -> List[str]:
    """Dominant topic terms of a document (frequency × early-position weight).

    This is how a vague question ('do reseech') + a PDF still yields a real
    search topic: the document itself defines what to search for.
    """
    if not text:
        return []
    stopwords = {
        "chapter", "figure", "equation", "equations", "problem", "problems",
        "example", "result", "results", "show", "shows", "shown", "using",
        "used", "based", "given", "known", "called", "allows", "allow",
        "depends", "becomes", "become", "takes", "take", "gives", "give",
        "three", "many", "much", "also", "thus", "hence", "therefore",
        "however", "within", "between", "which", "where", "when", "while",
        "since", "shall", "will", "would", "could", "should", "into",
        "over", "under", "this", "that", "with", "from", "have", "has",
        "been", "were", "was", "are", "not", "no", "nor", "never",
    }
    words = re.findall(r"[a-z][a-z\-]+", text.lower())
    counts: Dict[str, int] = {}
    for idx, word in enumerate(words):
        if len(word) < 4 or word in stopwords:
            continue
        counts[word] = counts.get(word, 0) + (3 if idx < 250 else 1)
    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    return [w for w, _c in ranked[:limit]]


def extract_key_claims(text: str, limit: int = 3) -> List[str]:
    """Pick the most claim-like sentences from document_context (heuristic)."""
    if not text:
        return []
    # Join PDF line-breaks / hyphenation first, otherwise sentences fragment
    text = re.sub(r"-\s*\n\s*", "", text)
    text = re.sub(r"\s+", " ", text.replace("\n", " "))
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    scored = []
    for idx, sentence in enumerate(sentences):
        words = sentence.split()
        if not (6 <= len(words) <= 45):
            continue
        low = sentence.lower()
        score = sum(1 for kw in _CLAIM_KEYWORDS if kw in low)
        if re.search(r"\d", sentence):
            score += 1
        # Prefer earlier sentences slightly (abstracts/intros state claims early)
        scored.append((score - idx * 0.01, sentence[:300]))
    scored.sort(key=lambda item: item[0], reverse=True)
    claims: List[str] = []
    for _score, sentence in scored:
        if sentence not in claims:
            claims.append(sentence)
        if len(claims) >= limit:
            break
    return claims


def _get_json(url: str, timeout: int = 6) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "AXYYM/0.1 (research platform)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _fetch_semantic_scholar(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    url = (
        "https://api.semanticscholar.org/graph/v1/paper/search?"
        + urllib.parse.urlencode(
            {"query": query, "limit": limit, "fields": "title,abstract,year,externalIds,authors,url"}
        )
    )
    data = _get_json(url)
    papers = []
    for p in data.get("data", []) or []:
        ext = p.get("externalIds") or {}
        papers.append(
            {
                "title": p.get("title") or "",
                "authors": [a.get("name", "") for a in (p.get("authors") or [])],
                "year": p.get("year"),
                "doi": ext.get("DOI"),
                "url": p.get("url"),
                "source": "semantic_scholar",
                # Verbatim abstract vault (mechanism: citation laundering)
                "abstract": (p.get("abstract") or "")[:2000],
            }
        )
    return [p for p in papers if p["title"]]


_QUERY_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "does", "did", "can", "could", "should", "would", "what", "which", "when",
    "cross", "verify", "cross-verify", "claims", "attached", "paper", "papers",
    "literature", "external", "against", "uploaded", "study", "studies",
    "research", "question", "evidence", "current", "say", "says",
    "summarize", "summary", "pdf", "audit", "verification", "using", "used",
    "not", "no", "nor", "never", "into", "over", "under", "between",
    "about", "me", "so", "do", "does", "done", "make", "give",
}


def _keyword_query(text: str, limit: int = 6) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]+", (text or "").lower())
    kept = [w for w in words if len(w) > 2 and w not in _QUERY_STOPWORDS]
    return " ".join(kept[:limit])


def _fetch_arxiv(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """arXiv live search. Long AND queries return almost nothing, so try
    3 keywords, then 2, then 1 — first non-empty result set wins."""
    all_keywords = _keyword_query(query, limit=6).split() or query.split()[:2]
    widths = []
    for width in (3, 2, 1):
        candidate = all_keywords[:width]
        if candidate and candidate not in widths:
            widths.append(candidate)

    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    for keywords in widths:
        search_query = "+AND+".join(f"all:{urllib.parse.quote(w)}" for w in keywords)
        url = (
            "https://export.arxiv.org/api/query?"
            + urllib.parse.urlencode(
                {"start": 0, "max_results": limit, "sortBy": "relevance", "sortOrder": "descending"}
            )
            + f"&search_query={search_query}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "AXYYM/0.1 (research platform)"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                root = ET.fromstring(resp.read().decode("utf-8", errors="ignore"))
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            # arXiv throttles bursts: back off once and retry same width
            print("[AXYYM] WARNING: arXiv 429 rate-limit — backing off 4s and retrying.", flush=True)
            time.sleep(4)
            req = urllib.request.Request(url, headers={"User-Agent": "AXYYM/0.1 (research platform)"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                root = ET.fromstring(resp.read().decode("utf-8", errors="ignore"))
        papers = []
        for entry in root.findall("atom:entry", ns):
            title = " ".join((entry.findtext("atom:title", default="", namespaces=ns) or "").split())
            if not title:
                continue
            published = entry.findtext("atom:published", default="", namespaces=ns) or ""
            doi = entry.findtext("arxiv:doi", default=None, namespaces=ns)
            arxiv_id = (entry.findtext("atom:id", default="", namespaces=ns) or "").rstrip("/").rsplit("/", 1)[-1]
            authors = [
                (a.findtext("atom:name", default="", namespaces=ns) or "").strip()
                for a in entry.findall("atom:author", ns)
            ]
            papers.append(
                {
                    "title": title,
                    "authors": [a for a in authors if a],
                    "year": int(published[:4]) if published[:4].isdigit() else None,
                    "doi": doi,
                    "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None,
                    "arxiv_id": arxiv_id or None,
                    "source": "arxiv",
                    "abstract": " ".join(
                        (entry.findtext("atom:summary", default="", namespaces=ns) or "").split()
                    )[:2000],
                }
            )
        if papers:
            return papers
    return []


def _fetch_openalex(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        {"search": _keyword_query(query, limit=4) or query, "per-page": limit, "mailto": "axyym-research@example.com"}
    )
    data = _get_json(url, timeout=8)
    papers = []
    for w in data.get("results", []) or []:
        title = w.get("display_name") or w.get("title") or ""
        if not title:
            continue
        # Reconstruct abstract from inverted index
        abstract = ""
        inv = w.get("abstract_inverted_index") or {}
        if inv:
            words: Dict[int, str] = {}
            for word, positions in inv.items():
                for pos in positions:
                    words[pos] = word
            abstract = " ".join(words[i] for i in sorted(words))[:2000]
        doi_raw = w.get("doi") or ""
        doi = doi_raw.replace("https://doi.org/", "") or None
        landing = ((w.get("primary_location") or {}).get("landing_page_url")) or doi_raw or w.get("id")
        authors = []
        for authorship in w.get("authorships", []) or []:
            name = ((authorship.get("author") or {}).get("display_name") or "").strip()
            if name:
                authors.append(name)
        papers.append(
            {
                "title": title,
                "authors": authors,
                "year": w.get("publication_year"),
                "doi": doi,
                "url": landing,
                "source": "openalex",
                "abstract": abstract,
            }
        )
    return papers


def _err_text(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if code:
        return f"HTTP {code}: {str(exc)[:180]}"
    return f"{type(exc).__name__}: {str(exc)[:180]}"


def _fetch_external_papers(queries: List[str], cap: int = 8, ref_terms: Optional[List[str]] = None, errors: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Live multi-source fetch: Semantic Scholar -> arXiv -> OpenAlex backup.

    Logs a clear warning for every failed source (never silent), dedupes by
    DOI/url/title, caps the result set.
    """
    collected: List[Dict[str, Any]] = []
    seen = set()

    def add(papers, source_name, query):
        added = 0
        for paper in papers or []:
            title_key = re.sub(
                r"[^a-z0-9]+", " ", (paper.get("title") or "").lower()
            ).strip()
            key = (paper.get("doi") or paper.get("url") or "").lower() or title_key
            # Dedupe by DOI/url AND by normalized title (same work via arXiv + OpenAlex)
            if not key or key in seen or (title_key and f"title:{title_key}" in seen):
                continue
            seen.add(key)
            if title_key:
                seen.add(f"title:{title_key}")
            paper.setdefault("source", source_name)
            collected.append(paper)
            added += 1
        return added

    for query in queries:
        if not query or len(collected) >= cap:
            continue
        got = 0
        try:
            got += add(_fetch_semantic_scholar(query, limit=5), "semantic_scholar", query)
        except Exception as exc:
            logger.warning("Semantic Scholar fetch failed for %r: %s", query[:80], _err_text(exc))
            print(f"[AXYYM] WARNING: Semantic Scholar unavailable ({_err_text(exc)[:160]}) — trying arXiv/OpenAlex.", flush=True)
            if errors is not None:
                errors.append(f"Semantic Scholar query={query[:40]!r}: {_err_text(exc)}")
        if got < 2:
            try:
                got += add(_fetch_arxiv(query, limit=5), "arxiv", query)
            except Exception as exc:
                logger.warning("arXiv fetch failed for %r: %s", query[:80], _err_text(exc))
                print(f"[AXYYM] WARNING: arXiv unavailable ({_err_text(exc)[:160]}) — trying OpenAlex.", flush=True)
                if errors is not None:
                    errors.append(f"arXiv query={query[:40]!r}: {_err_text(exc)}")
        if got < 2:
            try:
                got += add(_fetch_openalex(query, limit=5), "openalex", query)
            except Exception as exc:
                logger.warning("OpenAlex fetch failed for %r: %s", query[:80], _err_text(exc))
                print(f"[AXYYM] WARNING: OpenAlex unavailable ({_err_text(exc)[:160]}).", flush=True)
                if errors is not None:
                    errors.append(f"OpenAlex query={query[:40]!r}: {_err_text(exc)}")

    # Relevance gate: drop tangential hits (title/abstract must mention the
    # topic/question terms), then rank by overlap. Never drops to empty if
    # everything scored 0 (keeps fetch order as last resort).
    if ref_terms:
        terms = [t.lower() for t in ref_terms if t and len(t) > 2]
        if terms:
            scored = []
            for paper in collected:
                title = (paper.get("title") or "").lower()
                haystack = title + " " + (paper.get("abstract") or "").lower()
                score = sum(3 if t in title else 1 if t in haystack else 0 for t in terms)
                scored.append((score, paper))
            relevant = [p for s, p in sorted(scored, key=lambda x: x[0], reverse=True) if s > 0]
            if relevant and len(relevant) < len(collected):
                print(
                    f"[AXYYM] Relevance filter: kept {len(relevant)}/{len(collected)} papers matching {terms[:6]}.",
                    flush=True,
                )
                collected = relevant
            elif relevant:
                collected = [p for _s, p in sorted(scored, key=lambda x: x[0], reverse=True)]
    return collected[:cap]


# ---------------------------------------------------------------------------
# Node 1: Research Lead
# ---------------------------------------------------------------------------
async def research_lead_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]
    question = state.get("research_question", "")
    csv_schema = state.get("csv_schema") or {}
    columns = list(csv_schema.get("columns") or [])
    dependent, independent = detect_variables(columns)
    document_context = state.get("document_context") or ""
    topic_terms = extract_topic_terms(document_context, limit=6) if document_context else []

    prompt = (
        "You are the Research Lead agent. Return ONLY JSON with keys: "
        "sub_questions (list[str]), literature_keywords (list[str]), "
        "candidate_variables (list[str], only from the columns below), "
        f"required_tests (list[str]). Question: {question}. "
        f"Columns: {columns}."
        + (
            " An uploaded document is attached — derive sub_questions and "
            "literature_keywords from the document's own topic "
            f"(dominant terms: {topic_terms}) especially if the question is vague. "
            f"Document excerpt: {document_context[:2000]}"
            if document_context
            else ""
        )
    )
    dump = await _try_llm_json(
        "gemini", os_get("MODEL_LEAD", "gemini-helium"), prompt, ResearchLeadOutput,
        timeout=15,
        groq_fallback_model=os_get("MODEL_CRITIC", "openai/gpt-oss-120b"),
    )
    llm_used = bool(
        dump
        and (
            all(v in columns for v in dump.get("candidate_variables", []))
            or (not columns and dump.get("literature_keywords"))
        )
    )
    if llm_used:
        payload = dump
    elif document_context or state.get("text_only"):
        topic_phrase = " ".join(topic_terms[:3]) or question
        payload = {
            "sub_questions": [
                question,
                f"What does external evidence say about {topic_phrase}?",
                (
                    "Which claims in the uploaded document are corroborated or contradicted by external studies?"
                    if document_context
                    else "What are the main agreements and gaps in current literature?"
                ),
            ],
            "literature_keywords": topic_terms[:4]
            or [w for w in question.split() if len(w) > 3][:4],
            "candidate_variables": columns,
            "required_tests": ["literature_search"],
        }
    else:
        payload = {
            "sub_questions": [
                question,
                f"Is {independent} associated with {dependent}?",
                "Which covariates could confound that association?",
            ],
            "literature_keywords": [independent, dependent],
            "candidate_variables": columns,
            "required_tests": ["ols", "correlation"],
        }
    payload["llm_used"] = llm_used

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "research_lead",
            "llm_generated" if llm_used else "deterministic_fallback",
            payload, verified_by_python=False,
        )
    finally:
        db.close()

    return {
        "current_node": "research_lead",
        "completed_nodes": ["research_lead"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"research_lead": saved["version"]},
        "lead_keywords": payload.get("literature_keywords") or [independent, dependent],
    }


# ---------------------------------------------------------------------------
# Node 2: Literature (parallel with Data)
# ---------------------------------------------------------------------------
async def literature_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """Live external research: Semantic Scholar + arXiv (+ OpenAlex backup).

    Builds 2-3 targeted queries from the research question, lead keywords,
    and key claims extracted from an uploaded PDF (document_context).
    Never echoes the PDF as the answer — the PDF is one auditable source.
    """
    run_id = state["run_id"]
    question = state.get("research_question", "") or ""
    keywords = state.get("lead_keywords") or []
    document_context = state.get("document_context") or ""

    # Query strategy: document TOPIC first (a vague question like "do reseech"
    # must search the PDF's subject, not the typo), then an informative
    # question, then short keyword forms of the top PDF claims.
    topic_terms = extract_topic_terms(document_context, limit=6) if document_context else []
    queries: List[str] = []
    topic_query = " ".join(topic_terms[:4])
    if topic_query:
        queries.append(topic_query)
    question_keywords = _keyword_query(question, limit=4)
    if question.strip() and len(question_keywords.split()) >= 2:
        queries.append(question.strip()[:160])
    for claim in extract_key_claims(document_context, limit=2):
        claim_query = _keyword_query(claim, limit=4)
        if claim_query:
            queries.append(claim_query)
    keyword_query = " ".join(
        str(k) for k in keywords if str(k).strip() and len(str(k).strip()) > 2
    )
    if keyword_query and _keyword_query(keyword_query, limit=4):
        queries.append(_keyword_query(keyword_query, limit=4))
    # Dedupe, cap at 3 targeted queries
    deduped: List[str] = []
    for q in queries:
        if q and q not in deduped:
            deduped.append(q)
    queries = deduped[:3]

    ref_terms = topic_terms + question_keywords.split()
    papers: List[Dict[str, Any]] = []
    fetch_errors: List[str] = []
    if queries:
        papers = await asyncio.to_thread(
            _fetch_external_papers, queries, 8, ref_terms, fetch_errors
        )

    verified = bool(papers)
    if verified:
        findings = []
        for p in papers:
            first_sentence = ""
            abstract = (p.get("abstract") or "").strip()
            if abstract:
                first_sentence = _truncate_words(re.split(r"(?<=[.!?])\s+", abstract)[0], 220)
            suffix = f": {first_sentence}" if first_sentence else ""
            findings.append(f"{p.get('title')} ({p.get('year')}) [{p.get('source', 'external')}]{suffix}")
        sources_used = sorted({str(p.get("source") or "external") for p in papers})
        source_tool = "+".join(sources_used) + "_api"
    else:
        logger.warning("Literature search returned no external papers for queries=%s — offline fallback", [q[:60] for q in queries])
        print(
            "[AXYYM] WARNING: Live literature search returned no papers "
            f"(queries={queries[:2]}) — offline fallback in use; report will state this clearly.",
            flush=True,
        )
        error_summary = "; ".join(fetch_errors[:3]) if fetch_errors else "all sources returned no matches"
        findings = [
            f"Offline mode: all live literature sources failed or returned no matches ({error_summary}); synthesis is based on the research question only."
            if state.get("text_only")
            else f"Offline mode: all live literature sources failed or returned no matches ({error_summary}); proceed from dataset variables only."
        ]
        source_tool = "offline_fallback"

    payload = LiteratureOutput(
        papers=papers, key_findings=findings, verified_by_tool=verified
    ).model_dump()
    payload.update(
        {
            "queries": queries,
            "topic_terms": topic_terms,
            "external_count": len(papers),
            "fetch_errors": fetch_errors,
            "offline_fallback": not verified,
            "has_document_context": bool(document_context),
        }
    )

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "literature", source_tool, payload, verified_by_python=False
        )
    finally:
        db.close()

    paper_ids = [
        p.get("doi") or p.get("arxiv_id") or p.get("url") or (p.get("title", "")[:40])
        for p in papers
        if p.get("title")
    ]
    return {
        "current_node": "literature",
        "completed_nodes": ["literature"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"literature": saved["version"]},
        "literature_paper_ids": paper_ids,
        "external_papers_count": len(papers),
    }


# ---------------------------------------------------------------------------
# Node 3: Data (parallel with Literature)
# ---------------------------------------------------------------------------
async def data_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]
    csv_path = state.get("csv_path") or ""

    # Text-only mode: no dataset uploaded — skip pandas entirely.
    if state.get("text_only") or not csv_path or not Path(csv_path).exists():
        payload = {
            "column_stats": {},
            "distributions": {},
            "shape": {"rows": 0, "cols": 0},
            "columns": [],
            "numeric_columns": [],
            "missingness": {},
            "correlations": {},
            "verified_by_python": False,
            "text_only": True,
            "note": (
                "PDF document mode: uploaded PDF read as document text (no tabular "
                "dataset extracted); claim synthesis + literature cross-verification only."
                if state.get("document_context") or state.get("file_type") == "pdf"
                else "No dataset provided (text-only mode); literature synthesis only."
            ),
        }
        db = SessionLocal()
        try:
            saved = save_artifact(
                db, run_id, "data", "no_dataset", payload, verified_by_python=False
            )
        finally:
            db.close()
        return {
            "current_node": "data",
            "completed_nodes": ["data"],
            "last_artifact_id": saved["artifact_id"],
            "artifact_versions": {"data": saved["version"]},
            "data_columns": [],
            "data_numeric_columns": [],
            "text_only": True,
        }

    result = await asyncio.to_thread(run_descriptive_stats, csv_path)
    ok = result.get("status") == "ok"
    if ok:
        payload = {
            "column_stats": result.get("column_stats", {}),
            "distributions": {},
            "shape": result.get("shape", {"rows": 0, "cols": 0}),
            "columns": result.get("columns", []),
            "numeric_columns": result.get("numeric_columns", []),
            "missingness": result.get("missingness", {}),
            "correlations": result.get("correlations", {}),
            "verified_by_python": True,
        }
    else:
        payload = {
            "column_stats": {},
            "distributions": {},
            "shape": {"rows": 0, "cols": 0},
            "columns": list((state.get("csv_schema") or {}).get("columns") or []),
            "numeric_columns": [],
            "missingness": {},
            "correlations": {},
            "verified_by_python": False,
            "error": result.get("message", "descriptive stats failed"),
        }

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "data", "pandas_sandbox", payload, verified_by_python=ok
        )
    finally:
        db.close()

    return {
        "current_node": "data",
        "completed_nodes": ["data"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"data": saved["version"]},
        "data_columns": payload["columns"],
        "data_numeric_columns": payload["numeric_columns"],
    }


# ---------------------------------------------------------------------------
# Node 4: Hypothesis
# ---------------------------------------------------------------------------
async def hypothesis_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]

    # Text-only mode: frame a literature-synthesis question, no variables.
    if state.get("text_only"):
        question = state.get("research_question", "")
        db = SessionLocal()
        try:
            lit = get_latest_artifact(db, run_id, "literature")
        finally:
            db.close()
        paper_ids = state.get("literature_paper_ids") or []
        if not paper_ids and lit:
            paper_ids = [
                p.get("doi") or (p.get("title") or "")[:40]
                for p in (lit["payload"].get("papers") or [])
                if p.get("title")
            ]
        document_context = state.get("document_context") or ""
        claims = extract_key_claims(document_context, limit=3)
        external_papers = ((lit or {}).get("payload") or {}).get("papers") or []
        test_family = (
            "literature_cross_verification" if document_context else "literature_synthesis"
        )
        test_spec = {
            "dependent_variable": "",
            "independent_variables": [],
            "test_family": test_family,
            "subgroup_filter": None,
        }
        spec_hash = lock_preregistration({"test_spec": test_spec})

        hypotheses = None
        llm_used = False
        if document_context and claims:
            # Cross-verification: the PDF is ONE auditable source, not the answer.
            prompt = (
                "You are the Hypothesis agent. An uploaded PDF is ONE source to audit, "
                "never the whole answer — do NOT summarize it. Cross-verify its key claims "
                "against the external papers below and frame verification hypotheses. "
                "Return ONLY JSON: {\"hypotheses\": [{\"h0\": str, \"h1\": str, "
                "\"independent_var\": \"\", \"dependent_var\": \"\", "
                "\"test_type\": \"literature_cross_verification\", "
                "\"motivating_paper_ids\": [doi/arxiv/url ids from the external list only], "
                "\"external_paper_ids\": [same ids], \"pdf_claim\": str, "
                "\"test_spec\": {...}}], \"verified_by_python\": false}. "
                f"Research question: {question}. PDF claims to audit: {claims}. "
                "External papers: "
                f"{[{ 'title': p.get('title'), 'year': p.get('year'), 'doi': p.get('doi'), 'arxiv_id': p.get('arxiv_id'), 'url': p.get('url'), 'source': p.get('source')} for p in external_papers[:8]]}."
            )
            dump = await _try_llm_json(
                "gemini", os_get("MODEL_HYPOTHESIS", "gemini-4-hydrogen"), prompt,
                HypothesisOutput, timeout=15,
                groq_fallback_model=os_get("MODEL_CRITIC", "openai/gpt-oss-120b"),
            )
            if dump and dump.get("hypotheses"):
                hypotheses = dump["hypotheses"]
                llm_used = True
                for h in hypotheses:
                    h.setdefault("independent_var", "")
                    h.setdefault("dependent_var", "")
                    h.setdefault("test_type", "literature_cross_verification")
                    h.setdefault("motivating_paper_ids", paper_ids[:3])
                    h.setdefault("external_paper_ids", paper_ids[:3])
                    h.setdefault("test_spec", test_spec)

        if not hypotheses:
            if claims:
                hypotheses = [
                    {
                        "h0": f"H0: External literature does not corroborate this claim from the uploaded PDF: {claim}",
                        "h1": f"H1: External literature corroborates this claim from the uploaded PDF: {claim}",
                        "independent_var": "",
                        "dependent_var": "",
                        "test_type": "literature_cross_verification",
                        "motivating_paper_ids": paper_ids[:3],
                        "external_paper_ids": paper_ids[:3],
                        "pdf_claim": claim,
                        "test_spec": test_spec,
                    }
                    for claim in claims
                ]
            else:
                hypotheses = [
                    {
                        "h0": "H0: Current literature does not support a consistent claim relevant to the research question.",
                        "h1": f"H1: Current literature supports a consistent claim relevant to: {question}",
                        "independent_var": "",
                        "dependent_var": "",
                        "test_type": "literature_synthesis",
                        "motivating_paper_ids": paper_ids[:3],
                        "external_paper_ids": paper_ids[:3],
                        "test_spec": test_spec,
                    }
                ]

        hypothesis_text = (
            f"Cross-verification mode: uploaded PDF audited against {len(external_papers)} external paper(s) from live search."
            if document_context
            else "Text-only mode: no dataset provided — synthesis question framed for literature review."
        )
        payload = {
            "hypotheses": hypotheses,
            "test_spec": test_spec,
            "verified_by_python": False,
            "llm_used": llm_used,
            "text_only": True,
            "document_claims": claims,
            "mode": "cross_verification" if document_context else "synthesis",
            "external_count": len(external_papers),
        }
        db = SessionLocal()
        try:
            saved = save_artifact(
                db, run_id, "hypothesis",
                "llm_generated" if llm_used else "deterministic_fallback", payload,
                verified_by_python=False, test_spec_hash=spec_hash,
                registration_tier="EXPLORATORY",
            )
        finally:
            db.close()
        return {
            "current_node": "hypothesis",
            "completed_nodes": ["hypothesis"],
            "last_artifact_id": saved["artifact_id"],
            "artifact_versions": {"hypothesis": saved["version"]},
            "dependent_var": "",
            "independent_var": "",
            "test_spec": test_spec,
            "test_spec_hash": spec_hash,
            "hypothesis_text": hypothesis_text,
            "text_only": True,
        }

    columns = state.get("data_columns") or list(
        (state.get("csv_schema") or {}).get("columns") or []
    )
    numeric = state.get("data_numeric_columns") or columns
    dependent, independent = detect_variables(columns, numeric)

    db = SessionLocal()
    try:
        lit = get_latest_artifact(db, run_id, "literature")
    finally:
        db.close()
    paper_ids = state.get("literature_paper_ids") or []
    if not paper_ids and lit:
        paper_ids = [
            p.get("doi") or (p.get("title") or "")[:40]
            for p in (lit["payload"].get("papers") or [])
            if p.get("title")
        ]

    prompt = (
        "You are the Hypothesis agent. Return ONLY JSON matching: hypotheses "
        "(list of {h0,h1,independent_var,dependent_var,test_type,"
        "motivating_paper_ids,test_spec}), verified_by_python=false. "
        f"Variables must be: dependent={dependent}, independent={independent}. "
        f"Columns: {columns}. Papers: {paper_ids}."
    )
    dump = await _try_llm_json(
        "gemini", os_get("MODEL_HYPOTHESIS", "gemini-4-hydrogen"), prompt, HypothesisOutput,
        timeout=15,
        groq_fallback_model=os_get("MODEL_CRITIC", "openai/gpt-oss-120b"),
    )
    llm_used = bool(dump and dump.get("hypotheses"))
    if llm_used:
        hyp = dump["hypotheses"][0]
        dependent = hyp.get("dependent_var") or dependent
        independent = hyp.get("independent_var") or independent
        test_spec = hyp.get("test_spec") or {
            "dependent_variable": dependent,
            "independent_variables": [independent],
            "test_family": "ols",
            "subgroup_filter": None,
        }
        hypotheses = dump["hypotheses"]
        for h in hypotheses:
            h.setdefault("dependent_var", dependent)
            h.setdefault("independent_var", independent)
            h.setdefault("test_type", "ols")
            h.setdefault("motivating_paper_ids", paper_ids[:2])
            h.setdefault("test_spec", test_spec)
    else:
        test_spec = {
            "dependent_variable": dependent,
            "independent_variables": [independent],
            "test_family": "ols",
            "subgroup_filter": None,
        }
        hypotheses = [
            {
                "h0": f"H0: {independent} is not associated with {dependent} (β1 = 0)",
                "h1": f"H1: {independent} is associated with {dependent} (β1 ≠ 0)",
                "independent_var": independent,
                "dependent_var": dependent,
                "test_type": "ols",
                "motivating_paper_ids": paper_ids[:2],
                "test_spec": test_spec,
            }
        ]

    spec_hash = lock_preregistration({"test_spec": test_spec})
    hypothesis_text = (
        "Preregistered Confirmatory Hypotheses locked "
        f"(H₀: β₁ = 0, H₁: β₁ ≠ 0) — {independent} → {dependent}."
    )
    payload = {
        "hypotheses": hypotheses,
        "test_spec": test_spec,
        "verified_by_python": False,
        "llm_used": llm_used,
    }

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "hypothesis",
            "llm_generated" if llm_used else "deterministic_fallback",
            payload, verified_by_python=False,
            test_spec_hash=spec_hash, registration_tier="CONFIRMATORY",
        )
    finally:
        db.close()

    return {
        "current_node": "hypothesis",
        "completed_nodes": ["hypothesis"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"hypothesis": saved["version"]},
        "dependent_var": dependent,
        "independent_var": independent,
        "test_spec": test_spec,
        "test_spec_hash": spec_hash,
        "hypothesis_text": hypothesis_text,
    }


# ---------------------------------------------------------------------------
# Node 5: Experiment
# ---------------------------------------------------------------------------
async def experiment_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]
    csv_path = state.get("csv_path") or ""
    dependent = state.get("dependent_var") or ""
    independent = state.get("independent_var") or ""

    # Text-only / PDF mode: never invent statistics without a tabular dataset.
    if state.get("text_only") or not csv_path or not Path(csv_path).exists():
        is_pdf = bool(state.get("document_context")) or state.get("file_type") == "pdf"
        reason = (
            "PDF document mode: no tabular dataset extracted from the PDF; no statistical experiment was run (claims audited vs literature instead)."
            if is_pdf
            else "No dataset provided (text-only mode); no statistical experiment was run."
        )
        payload = ExperimentOutput(
            execution_plan=(
                "PDF document mode; skip statistical execution (claim synthesis + cross-verification)"
                if is_pdf
                else "No dataset provided; skip statistical execution (text-only literature synthesis)"
            ),
            results={"status": "skipped", "reason": reason, "message": reason},
            warnings=[
                "PDF document mode — statistical tests not run on document text" if is_pdf
                else "No dataset provided — statistical tests not run"
            ],
            verified_by_python=False,
        ).model_dump()
        db = SessionLocal()
        try:
            saved = save_artifact(
                db, run_id, "experiment", "no_dataset", payload,
                verified_by_python=False, epistemic_tier=None,
                test_spec_hash=state.get("test_spec_hash"),
                registration_tier="EXPLORATORY",
            )
        finally:
            db.close()
        return {
            "current_node": "experiment",
            "completed_nodes": ["experiment"],
            "last_artifact_id": saved["artifact_id"],
            "artifact_versions": {"experiment": saved["version"]},
            "experiment_result": {
                "heading": "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE",
                "message": state.get("hypothesis_text") or reason,
                "artifact_id": saved["artifact_id"],
                "result": {
                    "model": "PDF claim synthesis (document mode)" if is_pdf else "Literature synthesis (no dataset)",
                    "status": "skipped",
                    "reason": reason,
                    "n": 0,
                    "dependent": dependent,
                    "independent": independent,
                    "confounders": [],
                    "registration_tier": "EXPLORATORY",
                    "epistemic_tier": None,
                },
            },
            "experiment_error": None,
            "text_only": True,
        }

    db = SessionLocal()
    try:
        data_art = get_latest_artifact(db, run_id, "data")
    finally:
        db.close()
    numeric = (
        (data_art or {}).get("payload", {}).get("numeric_columns")
        or state.get("data_numeric_columns")
        or []
    )
    screen_covariates = [
        c for c in numeric if c not in (dependent, independent)
    ][:8]

    retry_adjusted = bool(
        state.get("include_confounder") and state.get("suspected_confounder")
    )
    if retry_adjusted:
        primary_covariates = [state["suspected_confounder"]]
    else:
        primary_covariates = screen_covariates

    res = await asyncio.to_thread(
        run_ols, csv_path, dependent, independent, primary_covariates
    )

    # --- Error path -------------------------------------------------------
    if res.get("status") != "ok":
        message = res.get("message", "statsmodels execution failed")
        payload = ExperimentOutput(
            execution_plan=f"OLS {dependent} ~ {independent} (failed)",
            results={"status": "error", "message": message},
            warnings=[message],
            verified_by_python=False,
        ).model_dump()
        db = SessionLocal()
        try:
            saved = save_artifact(
                db, run_id, "experiment", "statsmodels_error", payload,
                verified_by_python=False,
                epistemic_tier="tier_1_assoc",
                test_spec_hash=state.get("test_spec_hash"),
                registration_tier="CONFIRMATORY",
            )
        finally:
            db.close()
        experiment_result = {
            "heading": "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE",
            "message": f"Experiment failed: {message}",
            "artifact_id": saved["artifact_id"],
            "result": {"status": "error", "message": message},
        }
        return {
            "current_node": "experiment",
            "completed_nodes": ["experiment"],
            "last_artifact_id": saved["artifact_id"],
            "artifact_versions": {"experiment": saved["version"]},
            "experiment_result": experiment_result,
            "experiment_error": message,
        }

    # --- Primary model ------------------------------------------------------
    primary = res["adjusted_model"] if (retry_adjusted and res.get("adjusted_model")) else {
        "coefficient": res["coefficient"],
        "p_value": res["p_value"],
        "ci": res["ci"],
        "r_squared": res.get("r_squared"),
        "n": res.get("n"),
        "residual_normal_p": (res.get("assumptions") or {}).get("residual_normal_p"),
    }
    epistemic_tier = "tier_2_adj_assoc" if retry_adjusted else "tier_1_assoc"

    if retry_adjusted:
        new_spec = {
            "dependent_variable": dependent,
            "independent_variables": [independent, state["suspected_confounder"]],
            "test_family": "ols",
            "subgroup_filter": None,
        }
        new_hash = hash_test_spec(new_spec)
        registration = tier_downgrade_if_changed(new_hash, state.get("test_spec_hash") or "")
        used_hash = new_hash
    else:
        registration = "CONFIRMATORY"
        used_hash = state.get("test_spec_hash")

    warnings: List[str] = []
    n_val = primary.get("n") or 0
    if n_val and n_val < 30:
        warnings.append(f"Small sample size n={n_val} (<30); interpret with caution")
    if not (res.get("assumptions") or {}).get("passed", True):
        warnings.append("Residual normality check failed (Shapiro p < 0.05)")

    results = {
        "status": "ok",
        "test_name": "ols",
        "dependent_var": dependent,
        "independent_vars": [independent],
        "coefficient": primary.get("coefficient"),
        "p_value": primary.get("p_value"),
        "ci": primary.get("ci"),
        "r_squared": primary.get("r_squared"),
        "n": primary.get("n"),
        "base_model": res.get("base_model"),
        "adjusted_model": res.get("adjusted_model"),
        "confounders": res.get("confounders") or [],
        "encoding": res.get("encoding") or {},
        "assumptions": res.get("assumptions") or {},
        "adjusted_p_bh": primary.get("p_value"),
        "adjusted_p_bonferroni": primary.get("p_value"),
    }
    payload = ExperimentOutput(
        execution_plan=(
            f"Run OLS regression predicting {dependent} from {independent}"
            + (f" adjusting for {state['suspected_confounder']}" if retry_adjusted else "")
            + "; screen covariates and check residual normality (statsmodels)"
        ),
        results=results,
        warnings=warnings,
        verified_by_python=True,
    ).model_dump()

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "experiment", "statsmodels.OLS", payload,
            verified_by_python=True, epistemic_tier=epistemic_tier,
            test_spec_hash=used_hash, registration_tier=registration,
        )
        # Append-only test ledger + BH-FDR / Bonferroni across all m tests
        db.execute(
            __import__("sqlalchemy").text(
                "INSERT INTO test_ledger (ledger_id, run_id, artifact_id, test_name, "
                "dependent_var, independent_vars, raw_p_value, sample_size, coefficient, "
                "confidence_interval, assumptions_passed, is_confirmatory, timestamp) "
                "VALUES (:lid, :run_id, :aid, :test_name, :dep, :indep, :raw_p, :n, "
                ":coef, :ci, :assump, :is_conf, :ts)"
            ),
            {
                "lid": f"{saved['artifact_id']}_ledger",
                "run_id": run_id,
                "aid": saved["artifact_id"],
                "test_name": "ols",
                "dep": dependent,
                "indep": json.dumps([independent]),
                "raw_p": primary.get("p_value"),
                "n": n_val if n_val else None,
                "coef": primary.get("coefficient"),
                "ci": json.dumps(primary.get("ci") or []),
                "assump": 1 if (res.get("assumptions") or {}).get("passed") else 0,
                "is_conf": 1 if registration == "CONFIRMATORY" else 0,
                "ts": utc_now(),
            },
        )
        db.commit()
        rows = db.execute(
            __import__("sqlalchemy").text(
                "SELECT ledger_id, raw_p_value FROM test_ledger "
                "WHERE run_id = :run_id ORDER BY timestamp"
            ),
            {"run_id": run_id},
        ).fetchall()
        raw_ps = [float(r[1]) for r in rows if r[1] is not None]
        bh = compute_bh_fdr(raw_ps)
        bonf = compute_bonferroni(raw_ps)
        j = 0
        for r in rows:
            if r[1] is None:
                continue
            db.execute(
                __import__("sqlalchemy").text(
                    "UPDATE test_ledger SET adjusted_p_bh = :bh, "
                    "adjusted_p_bonferroni = :bonf WHERE ledger_id = :lid"
                ),
                {"bh": bh[j], "bonf": bonf[j], "lid": r[0]},
            )
            if r[0] == f"{saved['artifact_id']}_ledger":
                results["adjusted_p_bh"] = bh[j]
                results["adjusted_p_bonferroni"] = bonf[j]
                payload["results"] = results
            j += 1
        db.commit()
        # Persist adjusted values back into the artifact payload
        db.execute(
            __import__("sqlalchemy").text(
                "UPDATE artifacts SET payload = :payload WHERE artifact_id = :aid"
            ),
            {"payload": json.dumps(payload, default=str), "aid": saved["artifact_id"]},
        )
        db.commit()
    finally:
        db.close()

    experiment_result = {
        "heading": "AXYYM RESEARCH ENGINE / EXPERIMENT PHASE",
        "message": state.get("hypothesis_text")
        or f"Preregistered hypotheses locked ({independent} → {dependent}).",
        "artifact_id": saved["artifact_id"],
        "result": {
            "model": "OLS Regression (adjusted)" if retry_adjusted else "OLS Regression",
            "n": primary.get("n"),
            "dependent": dependent,
            "dependent_var": dependent,
            "independent": independent,
            "independent_var": independent,
            "coefficient": primary.get("coefficient"),
            "ci": primary.get("ci"),
            "p_value": primary.get("p_value"),
            "p_fdr": results.get("adjusted_p_bh"),
            "adjusted_p_bh": results.get("adjusted_p_bh"),
            "adjusted_p_bonferroni": results.get("adjusted_p_bonferroni"),
            "r_squared": primary.get("r_squared"),
            "confounders": res.get("confounders") or [],
            "registration_tier": registration,
            "epistemic_tier": epistemic_tier,
        },
    }

    return {
        "current_node": "experiment",
        "completed_nodes": ["experiment"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"experiment": saved["version"]},
        "experiment_result": experiment_result,
        "experiment_error": None,
    }


# ---------------------------------------------------------------------------
# Node 6: Critic
# ---------------------------------------------------------------------------
async def critic_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]
    csv_path = state["csv_path"]
    dependent = state.get("dependent_var") or ""
    independent = state.get("independent_var") or ""
    retry_counts = dict(state.get("retry_counts") or {})
    max_retries = int(state.get("max_retries", 2))

    if model_mod.nvidia_key_missing():
        print(
            "[AXYYM] WARNING: NVIDIA_API_KEY is not set — Nemotron backup Critic "
            "unavailable. Groq will be used as fallback if needed.",
            flush=True,
        )

    db = SessionLocal()
    try:
        exp = get_latest_artifact(db, run_id, "experiment")
        data_art = get_latest_artifact(db, run_id, "data")
        lit = get_latest_artifact(db, run_id, "literature")
    finally:
        db.close()

    exp_payload = (exp or {}).get("payload", {})
    results = exp_payload.get("results", {}) if isinstance(exp_payload, dict) else {}
    data_payload = (data_art or {}).get("payload", {})

    verdict = "pass"
    failure_code: Optional[str] = None
    target_node: Optional[str] = None
    suspected: Optional[str] = None
    collapsed = False
    include_confounder = bool(state.get("include_confounder"))
    null_confirmed = False
    cross_verification: Optional[Dict[str, Any]] = None

    if results.get("status") == "skipped":
        # Text-only / PDF mode: synthesis is methodologically complete; no effect tested.
        # The uploaded PDF is audited against external papers, never echoed as the answer.
        methodology_valid = True
        effect_significant = False
        verdict = "pass"
        document_context = state.get("document_context") or ""
        external_papers = ((lit or {}).get("payload") or {}).get("papers") or []
        claims = extract_key_claims(document_context, limit=3)
        if document_context and external_papers and claims:
            corroborated = 0
            unsupported = 0
            details = []
            for claim in claims:
                verdicts = [
                    verify_entailment(claim, p.get("abstract") or "")
                    for p in external_papers
                    if (p.get("abstract") or "").strip()
                ]
                if "ENTAILED" in verdicts:
                    claim_status = "ENTAILED"
                    corroborated += 1
                elif "CONTRADICTED" in verdicts:
                    claim_status = "CONTRADICTED"
                    unsupported += 1
                else:
                    claim_status = "CITATION_OVERREACH"
                    unsupported += 1
                details.append({"claim": claim[:200], "status": claim_status})
            cross_verification = {
                "external_count": len(external_papers),
                "claims_checked": len(claims),
                "corroborated": corroborated,
                "unsupported": unsupported,
                "details": details,
            }
            feedback = (
                f"Cross-verification: {len(external_papers)} external paper(s) checked against "
                f"{len(claims)} claim(s) from the uploaded PDF — {corroborated} corroborated by "
                f"abstract overlap, {unsupported} unsupported/overreach. The PDF is treated as "
                "one auditable source, not the whole answer."
            )
        elif document_context:
            cross_verification = {
                "external_count": len(external_papers),
                "claims_checked": len(claims),
                "corroborated": 0,
                "unsupported": len(claims),
                "details": [{"claim": c[:200], "status": "UNVERIFIED"} for c in claims],
            }
            feedback = (
                "Uploaded PDF audited, but no external papers were retrieved to cross-verify "
                "its claims — treat PDF claims as unverified. No statistical experiment was run."
            )
        else:
            feedback = (
                "Text-only mode: no dataset was provided, so no statistical experiment "
                "was run — findings below are literature synthesis only, not tested effects."
            )
    elif results.get("status") == "error" or not results:
        methodology_valid = False
        effect_significant = False
        verdict = "revise"
        failure_code = "stats_error"
        target_node = "experiment"
        feedback = (
            f"Experiment execution failed ({results.get('message', 'no results')}). "
            "Fix the model specification and rerun."
        )
    else:
        n_val = results.get("n") or 0
        adj_p = results.get("adjusted_p_bh")
        if adj_p is None:
            adj_p = results.get("p_value")
        methodology_valid = bool(
            n_val and n_val >= 10 and results.get("coefficient") is not None
        )
        effect_significant = bool(adj_p is not None and float(adj_p) < 0.05)

        # Cross-family style red-team: confounder sensitivity when significant
        if effect_significant and not include_confounder:
            correlations = data_payload.get("correlations") or {}
            best_z: Optional[str] = None
            best_score = 0.0
            for cand in correlations:
                if cand in (dependent, independent):
                    continue
                try:
                    score = min(
                        abs(float(correlations.get(independent, {}).get(cand, 0) or 0)),
                        abs(float(correlations.get(dependent, {}).get(cand, 0) or 0)),
                    )
                except Exception:
                    continue
                if score > best_score:
                    best_score, best_z = score, cand
            if best_z and best_score > 0.05:
                controlled = await asyncio.to_thread(
                    run_ols, csv_path, dependent, independent, [best_z]
                )
                if controlled.get("status") == "ok" and controlled.get("adjusted_model"):
                    base_model = {
                        "coefficient": results.get("coefficient"),
                        "p_value": results.get("p_value"),
                    }
                    controlled_model = {
                        "coefficient": controlled["adjusted_model"].get("coefficient"),
                        "p_value": controlled["adjusted_model"].get("p_value"),
                    }
                    collapsed = check_confounder_sensitivity(base_model, controlled_model)
                    suspected = best_z

        if collapsed and suspected:
            verdict = "revise"
            failure_code = "bad_stat_assumption"
            target_node = "experiment"
            include_confounder = True
            feedback = (
                f"Suspected confounder {suspected}: the effect collapses in "
                f"sensitivity OLS (Y ~ X + {suspected}). Rerunning adjusted for {suspected}."
            )
        elif not methodology_valid:
            verdict = "revise"
            failure_code = "stats_error"
            target_node = "experiment"
            feedback = "Methodology check failed (insufficient data or missing estimate). Rerun experiment."
        elif null_result_terminal(methodology_valid, effect_significant):
            verdict = "pass"
            null_confirmed = True
            feedback = (
                "Methodology is valid but no significant effect after BH-FDR "
                "adjustment. Null result confirmed — no further fishing."
            )
        else:
            verdict = "pass"
            extra = (
                f" Checked confounder {suspected}: effect remains."
                if suspected and not collapsed
                else ""
            )
            feedback = f"Methodology valid and effect is significant after BH-FDR adjustment.{extra}"

    # Retry bookkeeping (bounded by graph guardrail)
    new_retry_counts = dict(retry_counts)
    if verdict == "revise" and target_node:
        new_retry_counts[target_node] = int(new_retry_counts.get(target_node, 0)) + 1

    assumptions_passed = bool((results.get("assumptions") or {}).get("passed", False))
    has_papers = bool(((lit or {}).get("payload", {}) or {}).get("papers"))
    payload = CriticOutput(
        verdict=verdict,
        rubric_scores={
            "statistical_validity": 1.0 if methodology_valid else 0.0,
            "assumption_checks": 1.0 if assumptions_passed else 0.0,
            "literature_alignment": 1.0 if has_papers else 0.5,
            "hypothesis_testability": 1.0 if state.get("test_spec") else 0.0,
        },
        failure_code=failure_code,
        target_node=target_node,
        feedback=feedback,
        suspected_confounder=suspected,
    ).model_dump()
    payload.update(
        {
            "methodology_valid": bool(methodology_valid),
            "effect_significant": bool(effect_significant),
            "confounder_collapsed": bool(collapsed),
            "include_confounder": bool(include_confounder),
            "text_only": results.get("status") == "skipped",
            "cross_verification": cross_verification,
            "llm_used": False,
        }
    )

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "critic", "deterministic_critic", payload, verified_by_python=False
        )
    finally:
        db.close()

    critic_result = {
        "heading": "AXYYM RESEARCH ENGINE / CRITIC & AUDITOR",
        "message": feedback,
        "artifact_id": saved["artifact_id"],
        "verdict": verdict,
        "methodology_valid": bool(methodology_valid),
        "effect_significant": bool(effect_significant),
        "suspected_confounder": suspected,
        "confounder_collapsed": bool(collapsed),
        "null_result_confirmed": bool(null_confirmed),
        "cross_verification": cross_verification,
    }

    update: Dict[str, Any] = {
        "current_node": "critic",
        "completed_nodes": ["critic"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"critic": saved["version"]},
        "critic_verdict": verdict,
        "critic_failure_code": failure_code,
        "critic_target_node": target_node,
        "critic_result": critic_result,
        "null_result_confirmed": bool(null_confirmed),
        "suspected_confounder": suspected if collapsed else state.get("suspected_confounder"),
        "include_confounder": bool(include_confounder),
    }
    if verdict == "revise":
        update["retry_counts"] = new_retry_counts
        update["last_failure_code"] = failure_code
    return update


# ---------------------------------------------------------------------------
# Node 7: Report
# ---------------------------------------------------------------------------
async def report_node(state: Dict[str, Any]) -> Dict[str, Any]:
    run_id = state["run_id"]
    question = state.get("research_question", "")
    dependent = state.get("dependent_var") or ""
    independent = state.get("independent_var") or ""

    db = SessionLocal()
    try:
        exp = get_latest_artifact(db, run_id, "experiment")
        critic = get_latest_artifact(db, run_id, "critic")
        lit = get_latest_artifact(db, run_id, "literature")
    finally:
        db.close()

    exp_payload = (exp or {}).get("payload", {})
    results = exp_payload.get("results", {}) if isinstance(exp_payload, dict) else {}
    critic_payload = (critic or {}).get("payload", {})
    tier = (exp or {}).get("epistemic_tier") or "tier_1_assoc"
    reg_tier = (exp or {}).get("registration_tier") or "CONFIRMATORY"
    exp_id = (exp or {}).get("artifact_id", "")
    is_pdf_mode = bool(state.get("document_context")) or state.get("file_type") == "pdf"

    null_confirmed = bool(
        state.get("null_result_confirmed")
        or critic_payload.get("null_result_confirmed")
        or (
            critic_payload.get("methodology_valid")
            and not critic_payload.get("effect_significant")
            and results.get("status") == "ok"
        )
    )

    if results.get("status") == "skipped":
        findings = ((lit or {}).get("payload", {}) or {}).get("key_findings") or []
        findings_text = "\n".join(str(f) for f in findings) if findings else "No external papers were retrieved in this run."
        confirmatory = (
            (
                "PDF document mode: the uploaded PDF was read as a document, not a "
                "tabular dataset, so no confirmatory statistical test was run on it. "
                "This report synthesizes the PDF's main claims and audits them "
                "against external literature (see Source Audit). "
                if is_pdf_mode
                else "No dataset was provided (text-only mode), so no confirmatory statistical "
                "test was run. This report is a literature synthesis only. "
            )
            + f"Literature findings: {findings_text}"
        )
    elif results.get("status") != "ok":
        confirmatory = f"Experiment did not complete: {results.get('message', 'unknown error')}."
    elif null_confirmed:
        confirmatory = (
            f"Null result confirmed: {independent} was not significantly associated "
            f"with {dependent} after BH-FDR adjustment "
            f"(adjusted p = {_fmt(results.get('adjusted_p_bh', results.get('p_value')))}, "
            f"n = {results.get('n')}). Fail to reject H₀."
        )
    elif tier == "tier_2_adj_assoc":
        z_name = state.get("suspected_confounder") or "covariate"
        ci = results.get("ci") or [None, None]
        confirmatory = (
            f"{independent} remains associated with {dependent} after adjusting "
            f"for {z_name}: β = {_fmt(results.get('coefficient'))} "
            f"(95% CI {_fmt(ci[0])} to {_fmt(ci[1])}), "
            f"BH-FDR adjusted p = {_fmt(results.get('adjusted_p_bh'))} (n = {results.get('n')})."
        )
    else:
        ci = results.get("ci") or [None, None]
        confirmatory = (
            f"{independent} is associated with {dependent}: "
            f"β = {_fmt(results.get('coefficient'))} "
            f"(95% CI {_fmt(ci[0])} to {_fmt(ci[1])}), "
            f"BH-FDR adjusted p = {_fmt(results.get('adjusted_p_bh'))} (n = {results.get('n')})."
        )

    if results.get("status") == "skipped":
        exploratory_note = (
            "PDF claim synthesis is registered as EXPLORATORY (document evidence, "
            "not a statistical test). Attach a CSV dataset to additionally run "
            "confirmatory statistical tests (OLS, BH-FDR, confounder checks)."
            if is_pdf_mode
            else "Text-only synthesis registered as EXPLORATORY. Attach a CSV dataset "
            "to run confirmatory statistical tests (OLS, BH-FDR, confounder checks)."
        )
    elif reg_tier == "EXPLORATORY":
        exploratory_note = (
            "Adjusted model was registered as EXPLORATORY because the test "
            "specification changed after preregistration."
        )
    else:
        exploratory_note = "No additional exploratory tests beyond the preregistered specification."
    conf_lines = []
    for c in results.get("confounders") or []:
        conf_lines.append(
            f"- {c.get('name')}: p = {_fmt(c.get('p_value'))}"
        )
    exploratory = exploratory_note
    if conf_lines:
        exploratory += "\n\nCovariate screening (joint model):\n" + "\n".join(conf_lines)

    # --- Background section: context for the research question ---
    lit_payload_bg = (lit or {}).get("payload") or {}
    lit_papers_bg = lit_payload_bg.get("papers") or []
    if results.get("status") == "skipped":
        if is_pdf_mode:
            background_section = (
                "This report examines an uploaded PDF document in response to the "
                f"research question: \"{question}\". No tabular dataset was extracted "
                "from the PDF, so the analysis is a document synthesis audited against "
                f"external literature ({len(lit_papers_bg)} papers retrieved). "
                "Findings should be interpreted as exploratory, not confirmatory."
            )
        else:
            background_section = (
                f"This report addresses the research question: \"{question}\". "
                "No dataset was provided (text-only mode), so the analysis is a "
                f"literature synthesis based on {len(lit_papers_bg)} retrieved external "
                "papers. No confirmatory statistical tests were performed; findings "
                "are exploratory and should be validated with a CSV dataset."
            )
    else:
        n = results.get("n")
        n_text = f" on n = {n} observations" if n is not None else ""
        background_section = (
            f"This report addresses the research question: \"{question}\". "
            f"The analysis tested the association between {independent} and {dependent}"
            f"{n_text}, using OLS regression with BH-FDR adjustment "
            f"(epistemic tier: {tier}). The report provides a confirmatory estimate of "
            "the effect, screens for confounders, and audits causal language. A "
            "reviewer (Critic) agent validated methodology before finalization."
        )

    # Test-to-Verb causal gate: downgrade any causal verb on Tier 1/2 text
    replacements = {
        "causes": "is associated with",
        "proves": "is associated with",
        "drives": "is associated with",
        "determines": "is associated with",
        "triggers": "is associated with",
    }
    for text_name in ("confirmatory", "exploratory"):
        text_val = confirmatory if text_name == "confirmatory" else exploratory
        for sentence in text_val.split(". "):
            if check_causal_verb(sentence, tier):
                for verb, repl in replacements.items():
                    text_val = text_val.replace(verb, repl)
                break
        if text_name == "confirmatory":
            confirmatory = text_val
        else:
            exploratory = text_val

    limitations: List[str] = []
    if critic_payload.get("verdict") == "revise" and not null_confirmed:
        limitations.append(str(critic_payload.get("feedback") or "Critic requested revision; retry budget exhausted."))
    for lim in state.get("unresolved_limitations") or []:
        if lim not in limitations:
            limitations.append(str(lim))
    if results.get("status") == "error":
        limitations.append("Experiment error recorded in test ledger; interpret report as partial.")
    elif results.get("status") == "skipped":
        limitations.append(
            "PDF document mode: no tabular dataset was extracted from the PDF, so no "
            "statistical tests were run on it; claims are audited against external "
            "literature instead."
            if is_pdf_mode
            else "Text-only mode: no dataset was provided, so no statistical tests were run."
        )

    # Citations: never cite coefficient / adjusted-p metrics whose values are None
    citations = []
    if exp_id and results.get("status") == "ok":
        if results.get("coefficient") is not None:
            citations.append(
                {"claim": _truncate_words(confirmatory, 200), "artifact_id": exp_id, "metric_key": "coefficient"}
            )
        adjusted_val = results.get("adjusted_p_bh")
        if adjusted_val is None:
            adjusted_val = results.get("p_value")
        if adjusted_val is not None:
            citations.append(
                {"claim": _truncate_words(confirmatory, 200), "artifact_id": exp_id, "metric_key": "adjusted_p_bh"}
            )
    lit_payload = (lit or {}).get("payload") or {}
    lit_papers = lit_payload.get("papers") or []
    lit_id = (lit or {}).get("artifact_id", "")
    if lit_id and lit_papers:
        citations.append(
            {
                "claim": f"External literature consulted ({len(lit_papers)} papers): " + "; ".join(
                    str(p.get("title", ""))[:80] for p in lit_papers[:3]
                ),
                "artifact_id": lit_id,
                "metric_key": "papers",
            }
        )
    cross_verification = critic_payload.get("cross_verification")
    critic_id = (critic or {}).get("artifact_id", "")
    if critic_id and cross_verification:
        citations.append(
            {
                "claim": str(critic_payload.get("feedback") or "")[:200],
                "artifact_id": critic_id,
                "metric_key": "cross_verification",
            }
        )

    # Source-audit section: uploaded PDF is one auditable source, never the whole answer
    audit_section = ""
    document_context = state.get("document_context") or ""
    if document_context or results.get("status") == "skipped":
        audited_claims = extract_key_claims(document_context, limit=3)
        pdf_lines = (
            "\n".join(f"- [Uploaded PDF] {c}" for c in audited_claims)
            if audited_claims
            else "- [Uploaded PDF] (no extractable claims)"
        )
        ext_lines = (
            "\n".join(
                f"- [External Literature] {p.get('title')} ({p.get('year')}) — "
                f"{p.get('doi') or p.get('arxiv_id') or p.get('url') or p.get('source', 'external')}"
                for p in lit_papers[:8]
            )
            if lit_papers
            else "- [External Literature] No external papers retrieved (offline fallback) — PDF claims are unverified."
        )
        detail_lines = ""
        if cross_verification and cross_verification.get("details"):
            detail_lines = "\n".join(
                f"- [{d.get('status')}] {d.get('claim', '')}"
                for d in cross_verification["details"]
            )
            verdict_summary = (
                f"\n\nCross-verification: {cross_verification.get('corroborated', 0)} corroborated, "
                f"{cross_verification.get('unsupported', 0)} unsupported/overreach "
                f"out of {cross_verification.get('claims_checked', 0)} PDF claim(s) checked "
                f"against {cross_verification.get('external_count', 0)} external paper(s)."
            )
        else:
            verdict_summary = "\n\nCross-verification unavailable (no external abstracts to check against)."
        audit_section = (
            "\n\n## Source Audit — Uploaded PDF vs External Literature\n\n"
            f"### [Uploaded PDF] claims audited\n{pdf_lines}\n\n"
            f"### [External Literature] retrieved live\n{ext_lines}\n\n"
            f"### Agreements / contradictions\n{detail_lines or '- [UNVERIFIED] No cross-check performed.'}"
            f"{verdict_summary}\n"
        )

    # PDF/text mode: synthesize the document's MAIN CLAIMS with the Report LLM
    # (grounded in the extracted claims + critic audit), instead of only
    # dumping external abstracts. Falls back to the template on any failure.
    synthesis_section = ""
    report_source = "template_report"
    if results.get("status") == "skipped" and document_context:
        try:
            claims_for_synthesis = extract_key_claims(document_context, limit=8)
            papers_text = "\n".join(
                f"- {p.get('title', '')} ({p.get('year', '')}): {_truncate_words((p.get('abstract') or ''), 350)}"
                for p in lit_papers[:8]
            ) or "- (no external papers retrieved)"
            details_text = "\n".join(
                f"- [{d.get('status')}] {d.get('claim', '')}"
                for d in ((cross_verification or {}).get("details") or [])
            ) or "- (cross-verification not performed)"
            synth_prompt = (
                "You are the Report agent. Synthesize the MAIN CLAIMS of the UPLOADED PDF "
                "below in response to the research question. Rules: (1) only claim what the "
                "PDF excerpt/extracted claims say — do not invent results, numbers, or "
                "citations; copy any numbers exactly as written in the claims; "
                "(2) for each main claim, note its critic audit status (ENTAILED / "
                "CONTRADICTED / CITATION_OVERREACH / unchecked) from the audit list; "
                "(3) external papers are supporting context only, never attribute their "
                "findings to the PDF; (4) output ONLY a markdown bullet list of the main "
                "claims with a one-line evidence note each, no preamble. "
                f"Research question: {question}\n\n"
                f"Extracted PDF claims:\n" + "\n".join(f"- {c}" for c in claims_for_synthesis)
                + f"\n\nCritic cross-verification:\n{details_text}"
                + f"\n\nExternal papers (context):\n{papers_text}"
                + f"\n\nPDF excerpt:\n{document_context[:8000]}"
            )
            # Primary: configured Report model (Gemini chain). Rescue: Groq
            # (MODEL_CRITIC's model) — fast/reliable when Gemini 503s.
            synth_text = ""
            synth_errors = []
            for prov, mid in (
                ("gemini", os_get("MODEL_REPORT", "gemini-helium")),
                ("groq", os_get("MODEL_CRITIC", "openai/gpt-oss-120b")),
            ):
                try:
                    synth_llm = model_mod.get_llm(model_id=mid, provider=prov)
                    synth_resp = await asyncio.wait_for(
                        asyncio.to_thread(synth_llm.invoke, synth_prompt), timeout=45
                    )
                    synth_text = _extract_text(getattr(synth_resp, "content", synth_resp)).strip()
                    if synth_text.startswith("```"):
                        synth_text = "\n".join(synth_text.splitlines()[1:]).rstrip("`").strip()
                    if len(synth_text) > 80:
                        break
                    synth_errors.append(f"{prov}/{mid}: empty/short response")
                except Exception as exc:
                    synth_errors.append(f"{prov}/{mid}: {str(exc)[:120]}")
            if len(synth_text) > 80:
                synthesis_section = f"\n\n## Synthesis — Main Claims from Uploaded PDF\n\n{synth_text}\n"
                report_source = "llm_synthesis+template"
            else:
                # Explicit degraded-mode banner: never masquerade template as
                # a completed LLM synthesis when both Gemini and Groq fail.
                err_detail = "; ".join(synth_errors)[:200] if synth_errors else "unknown error"
                synthesis_section = (
                    "\n\n## Synthesis — Main Claims from Uploaded PDF\n"
                    "\n⚠️ **Degraded mode:** LLM synthesis unavailable (both Gemini and Groq "
                    f"returned errors: {err_detail}). Showing raw retrieved abstracts "
                    "as-is — verify claims against source documents.\n\n"
                    + papers_text
                    + "\n"
                )
                report_source = "template_degraded"
                print(f"[AXYYM] WARNING: Report LLM synthesis failed ({err_detail}) — degraded banner shown.", flush=True)
        except Exception as exc:
            err_detail = str(exc)[:200]
            synthesis_section = (
                "\n\n## Synthesis — Main Claims from Uploaded PDF\n"
                "\n⚠️ **Degraded mode:** LLM synthesis unavailable "
                f"({err_detail}). Showing raw retrieved abstracts as-is — verify claims "
                "against source documents.\n\n"
                + papers_text
                + "\n"
            )
            report_source = "template_degraded"
            print(f"[AXYYM] WARNING: Report LLM synthesis failed ({err_detail}) — degraded banner shown.", flush=True)

    markdown = (
        f"# {question}\n\n"
        f"## Background\n\n{background_section}\n\n"
        f"## Confirmatory Findings\n\n{confirmatory}\n\n"
        f"## Exploratory Findings\n\n{exploratory}\n"
        f"{synthesis_section}\n"
        f"{audit_section}\n"
        f"## Limitations\n\n"
        + ("\n".join(f"- {lim}" for lim in limitations) if limitations else "- None recorded.")
        + f"\n\n## Citations\n\n" + ("\n".join(f"- `{c['artifact_id']}` · {c['metric_key']}" for c in citations) if citations else f"Source artifact: `{exp_id}`") + "\n"
    )

    payload = ReportOutput(
        markdown=markdown,
        artifact_citations=citations,
        unresolved_limitations=limitations,
        confirmatory_section=confirmatory,
        exploratory_section=exploratory,
        background_section=background_section,
    ).model_dump()
    payload["null_result_confirmed"] = bool(null_confirmed)
    # Badge mirrors GET /report logic: failure can never be CONFIRMATORY;
    # literature-only (PDF/text) runs are EXPLORATORY.
    failed = results.get("status") == "error" or critic_payload.get("methodology_valid") is False
    if null_confirmed and not failed:
        badge = "NULL_RESULT_CONFIRMED"
    elif failed:
        badge = "INCOMPLETE"
    elif results.get("status") == "skipped":
        badge = "EXPLORATORY"
    elif reg_tier:
        badge = str(reg_tier).upper()
    else:
        badge = "CONFIRMATORY"
    payload["badge"] = badge
    payload["registration_tier"] = reg_tier
    payload["text_only"] = results.get("status") == "skipped"

    db = SessionLocal()
    try:
        saved = save_artifact(
            db, run_id, "report", report_source, payload, verified_by_python=False
        )
    finally:
        db.close()

    return {
        "current_node": "report",
        "completed_nodes": ["report"],
        "last_artifact_id": saved["artifact_id"],
        "artifact_versions": {"report": saved["version"]},
        "status": "complete",
        "null_result_confirmed": bool(null_confirmed),
        "report_result": {
            "artifact_id": saved["artifact_id"],
            "null_result_confirmed": bool(null_confirmed),
        },
    }