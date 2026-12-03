"""Retrieve concise, query-relevant evidence from the project's Chroma store."""
import json
import os
import re
import sys

import chromadb
from sentence_transformers import SentenceTransformer

STOP_WORDS = {
    "should", "would", "could", "can", "the", "and", "for", "with", "from", "into", "about",
    "that", "this", "they", "them", "their", "what", "when", "where", "which", "who", "how",
    "does", "will", "have", "has", "had", "want", "need", "start", "launch", "idea", "decision",
}
ALIASES = {
    "food": {"food", "restaurant", "restaurants", "meal", "meals", "dining"},
    "delivery": {"delivery", "logistics", "lastmile", "last-mile"},
    "budget": {"budget", "runway", "savings", "cash", "capital", "funding", "afford", "spend", "cost", "costs"},
    "limited": {"limited", "tight", "lean", "small", "low", "constrained"},
    "startup": {"startup", "business", "venture", "founder", "founders", "company", "companies"},
    "ludhiana": {"ludhiana", "tier2", "tier-2", "tier", "city", "cities"},
    "pilot": {"pilot", "test", "trial", "experiment"},
    "customer": {"customer", "customers", "consumer", "consumers", "buyer", "buyers"},
    "demand": {"demand", "orders", "sales", "willingness", "purchase"},
}
GENERIC_PATTERNS = (
    "deeply rooted in data-driven commercial opportunities",
    "was deeply rooted in data-driven commercial opportunities",
)


def meaningful_terms(text):
    return {term for term in re.findall(r"[a-z0-9]+", text.lower()) if len(term) > 2 and term not in STOP_WORDS}


def query_concepts(query):
    terms = meaningful_terms(query)
    groups = []
    consumed = set()
    if (terms & ALIASES["budget"]) and (terms & ALIASES["limited"]):
        groups.append(ALIASES["budget"] | ALIASES["limited"])
        consumed.update(ALIASES["budget"] | ALIASES["limited"])
    for key, aliases in ALIASES.items():
        if key in {"budget", "limited"} and consumed & aliases:
            continue
        if terms & aliases:
            groups.append(aliases)
            consumed.update(aliases)
    groups.extend({term} for term in sorted(terms - consumed))
    return groups


def chosen_metrics_subset(existing, candidate):
    return existing < candidate


def retrieve_from_collection(query, collection, model, limit=5):
    count = collection.count()
    if not count:
        return []

    query_vector = model.encode(query, normalize_embeddings=True)
    result = collection.query(
        query_embeddings=[model.encode(query).tolist()],
        n_results=min(max(limit * 8, 40), count),
        include=["documents", "metadatas", "distances"],
    )
    concepts = query_concepts(query)
    proper_terms = {
        term.lower() for term in re.findall(r"\b[A-Z][a-z]{3,}\b", query)
        if term.lower() not in STOP_WORDS
    }
    available_proper_terms = proper_terms & set().union(*(
        meaningful_terms(doc or "") for doc in result["documents"][0]
    )) if proper_terms else set()
    candidates = []
    field_names = (
        "Problem Statement|Business Goal|Market & Economic Context|Competitor Situation|Customer Segment|"
        "Financials|Decision Considered|Strategic Rationale|Arguments in Favor|Arguments Against|Outcome|Lessons Learned"
    )

    for doc, metadata, distance in zip(result["documents"][0], result["metadatas"][0], result["distances"][0]):
        if not doc:
            continue
        normalized_doc = re.sub(r"(?<!\n)\n(?!\n)", " ", doc)
        normalized_doc = re.sub(rf"(?=(?:{field_names}):)", "\n", normalized_doc)
        passages = [re.sub(r"\s+", " ", part).strip(" -|;") for part in re.split(r"(?<=[.!?])\s+|\n+", normalized_doc)]
        passages = [part for part in passages if 5 <= len(part.split()) <= 70]
        if not passages:
            continue
        # Adjacent sentences can carry complementary specifics (for example a city
        # and its tier context), so score short windows as well as individual lines.
        passages.extend(
            f"{left} {right}"
            for left, right in zip(passages, passages[1:])
            if len(left.split()) + len(right.split()) <= 70
        )
        matched_proper_terms = available_proper_terms

        passage_vectors = model.encode(passages, normalize_embeddings=True)
        semantic_scores = passage_vectors @ query_vector
        ranked = []
        for semantic_score, passage in zip(semantic_scores.tolist(), passages):
            lower_passage = passage.lower()
            if any(pattern in lower_passage for pattern in GENERIC_PATTERNS):
                continue
            passage_terms = meaningful_terms(passage)
            matched = sum(bool(group & passage_terms) for group in concepts)
            coverage = matched / max(1, len(concepts))
            # Require multiple question details for multi-part queries; semantic similarity
            # alone was letting generic startup prose through.
            min_matches = 3 if len(concepts) >= 5 else (2 if len(concepts) >= 3 else 1)
            if matched < min_matches:
                continue
            proper_match = bool(matched_proper_terms & meaningful_terms(passage))
            score = 0.52 * float(semantic_score) + 0.40 * coverage + (0.08 if proper_match else 0.0)
            ranked.append((score, passage))
        ranked.sort(reverse=True)

        source = metadata.get("filename", "knowledge base") if metadata else "knowledge base"
        if metadata and metadata.get("decision_id"):
            source += f", case {metadata['decision_id']}"
        if metadata and metadata.get("year"):
            source += f" ({metadata['year']})"
        # Keep several non-redundant passages from a directly relevant source so
        # separate decision constraints (market, competition, runway) survive.
        for score, passage in ranked[:20]:
            candidates.append({
                "text": passage[:450], "source": source,
                "distance": float(distance), "relevance": score,
            })

    candidates.sort(key=lambda item: (item["relevance"], -item["distance"]), reverse=True)
    selected = []
    for item in candidates:
        terms = meaningful_terms(item["text"])
        if item["relevance"] < 0.36:
            continue
        metrics = set(re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|years?|months?|billion|million|crore|lakh)\b", item["text"].lower()))
        overlaps = [i for i, chosen in enumerate(selected) if chosen["source"] == item["source"] and metrics & chosen["metrics"]]
        if overlaps:
            # If the same statistic appears in a short window and a fuller passage,
            # keep the fuller passage with the extra decision-relevant detail.
            replace = [i for i in overlaps if chosen_metrics_subset(selected[i]["metrics"], metrics)]
            if not replace:
                continue
            for index in reversed(replace):
                selected.pop(index)
        if any(len(terms & chosen["terms"]) / max(1, len(terms | chosen["terms"])) > 0.68 for chosen in selected):
            continue
        selected.append({"text": item["text"], "source": item["source"], "terms": terms, "metrics": metrics})
        if len(selected) >= limit:
            break
    return [{"text": item["text"], "source": item["source"]} for item in selected]


def retrieve(query, limit=5):
    path = os.getenv("CHROMA_DB_PATH", "./chroma_db")
    client = chromadb.PersistentClient(path=path)
    collection = client.get_collection("startup_knowledge")
    model = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
    return retrieve_from_collection(query, collection, model, limit)


if __name__ == "__main__":
    try:
        payload = json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.load(sys.stdin)
        print(json.dumps(retrieve(payload["query"], int(payload.get("limit", 5)))))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
