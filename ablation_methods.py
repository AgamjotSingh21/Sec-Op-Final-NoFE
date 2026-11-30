"""Reasoning and retrieval variants used by the ablation evaluation runner."""

import re

from agents import (
    against_agent,
    against_agent_round2,
    call_llm,
    clean_and_ensure_verdict,
    for_agent,
    for_agent_round2,
    judge_agent,
    questioner_agent,
    search_db,
)


METHODS = ("cow", "cove", "cod", "tot", "self_consistency", "self_rag")


def _score(text):
    match = re.search(r"CONFIDENCE(?:\s*SCORE)?\s*:\s*\[?\s*(\d{1,3})", text or "", re.I)
    return min(100, int(match.group(1))) if match and int(match.group(1)) <= 100 else None


def _debate(question, docs, concise=False):
    """Run both debate rounds and return their intermediate outputs."""
    if concise:
        prompt = "Answer in at most 4 concise bullet points. Do not repeat context.\n\n"
        pro = call_llm(
            "You advocate FOR a startup decision. Use only supplied evidence. " + prompt,
            f"Decision: {question}\nEvidence:\n" + "\n\n".join(docs[:3]),
        )
        con = call_llm(
            "You challenge a startup decision. Use only supplied evidence. " + prompt,
            f"Decision: {question}\nEvidence:\n" + "\n\n".join(docs[:3]),
        )
    else:
        pro, con = for_agent(question, docs), against_agent(question, docs)
    blind_spots, new_docs = questioner_agent(question, pro, con)
    all_docs = docs + new_docs
    pro2 = for_agent_round2(question, blind_spots, all_docs)
    con2 = against_agent_round2(question, blind_spots, all_docs)
    return pro, con, blind_spots, pro2, con2, all_docs


def _judge(question, debate, docs):
    pro, con, blind_spots, pro2, con2, _ = debate
    return judge_agent(question, pro, con, blind_spots, pro2, con2, docs)


def _verification_questions(question, draft):
    raw = call_llm(
        "Generate exactly three factual questions that could verify the draft's key claims. "
        "Return one question per line, without answers. If a claim is unsupported, ask about it.",
        f"Decision question:\n{question}\n\nDraft verdict:\n{draft}",
    )
    questions = [re.sub(r"^\s*(?:\d+[.)]|[-*])\s*", "", line).strip()
                for line in raw.splitlines() if line.strip()]
    return questions[:3]


def _confidence_adjusted(answer, method_score):
    """Attach a method score while preserving the judge's parsed output format."""
    normalized = clean_and_ensure_verdict(answer)
    confidence = _score(normalized)
    if confidence is not None and method_score is not None:
        # Keep confidence grounded in the judge score; expose the independent signal separately.
        normalized += f"\n\nMETHOD SCORE: {method_score}%"
    return normalized


def run_method(method, question, samples=3):
    if method not in METHODS:
        raise ValueError(f"Unknown method {method!r}; choose from {', '.join(METHODS)}")

    docs = search_db(question, n=5)
    details = {"method": method, "retrieved_documents": docs}

    if method == "self_consistency":
        count = max(2, samples)
        answers = [clean_and_ensure_verdict(_judge(question, _debate(question, docs), docs))
                   for _ in range(count)]
        verdicts = [re.search(r"VERDICT:\s*(CONDITIONAL GO|NO-GO|GO)", a, re.I).group(1).upper()
                    for a in answers]
        winner = max(dict.fromkeys(verdicts), key=verdicts.count)
        agreement = verdicts.count(winner) / count
        selected = next(a for a, v in zip(answers, verdicts) if v == winner)
        details.update({"sample_verdicts": verdicts, "agreement_score": round(agreement, 4)})
        return _confidence_adjusted(selected, agreement * 100), details, agreement * 100

    debate = _debate(question, docs, concise=(method == "cod"))
    pro, con, blind_spots, pro2, con2, all_docs = debate
    details["debate"] = {
        "round1_for": pro, "round1_against": con, "blind_spots": blind_spots,
        "round2_for": pro2, "round2_against": con2,
    }

    if method == "cow":
        answer = _judge(question, debate, all_docs)
        stage_assessment = call_llm(
            "Score each workflow stage's confidence from 0 to 100 based on evidence coverage and "
            "whether the stage addressed its task. Return exactly three lines: retrieval, verification, "
            "and synthesis, each followed by a numeric score.",
            f"Question: {question}\nEvidence: {all_docs}\n\nDebate and blind spots:\n"
            f"{pro}\n{con}\n{blind_spots}\n{pro2}\n{con2}\n\nFinal verdict:\n{answer}",
        )
        stage_scores = [int(value) for value in re.findall(r"\b(\d{1,3})\b", stage_assessment)
                        if int(value) <= 100][:3]
        score = sum(stage_scores) / len(stage_scores) if stage_scores else None
        details.update({"workflow_stage_confidence_scores": stage_scores,
                        "workflow_stage_assessment": stage_assessment})
        return _confidence_adjusted(answer, score), details, score

    if method == "cod":
        answer = _judge(question, debate, all_docs)
        lengths = [len(x.split()) for x in (pro, con, pro2, con2)]
        score = 100 / (1 + sum(lengths) / 400)
        details["intermediate_word_counts"] = lengths
        return _confidence_adjusted(answer, score), details, score

    if method == "cove":
        draft = _judge(question, debate, all_docs)
        questions = _verification_questions(question, draft)
        checks = []
        for verification_question in questions:
            evidence = search_db(verification_question, n=3)
            check = call_llm(
                "Check the claim using only the evidence. Start with SUPPORTED, CONTRADICTED, or UNKNOWN, "
                "then give one sentence explaining why.",
                f"Question: {verification_question}\nEvidence:\n" + "\n\n".join(evidence),
            )
            checks.append({"question": verification_question, "evidence": evidence, "check": check})
        verified_context = "\n".join(f"{item['question']}\n{item['check']}" for item in checks)
        answer = call_llm(
            "Revise the draft verdict after considering the independent verification results. "
            "Preserve the required VERDICT and CONFIDENCE lines and explain uncertainty.",
            f"Decision: {question}\nDraft:\n{draft}\nVerification results:\n{verified_context}",
        )
        answer = clean_and_ensure_verdict(answer)
        supported = sum(bool(re.match(r"\s*SUPPORTED\b", x["check"], re.I)) for x in checks)
        score = supported / len(checks) if checks else 0.0
        details.update({"verification_questions": checks, "verification_support_rate": round(score, 4)})
        return _confidence_adjusted(answer, score * 100), details, score * 100

    if method == "tot":
        paths_raw = call_llm(
            "Generate three genuinely distinct decision paths for the business question. "
            "Each path must include a proposed verdict and a short rationale. Number the paths.",
            f"Question: {question}\nEvidence:\n" + "\n\n".join(all_docs[:6]),
        )
        paths = [p.strip() for p in re.split(r"(?m)^\s*(?:PATH\s*)?\d+[.):]\s*", paths_raw) if p.strip()]
        paths = paths[:3]
        if not paths:
            paths = [paths_raw]
        evaluation = call_llm(
            "Score each path from 0 to 100 for evidence support, risk coverage, and consistency. "
            "Select the strongest path and explain the selection. Return a score for each path.",
            f"Question: {question}\nPaths:\n" + "\n\n".join(paths),
        )
        answer = call_llm(
            "Deliver the final verdict using the selected reasoning path. Follow the required verdict format.",
            f"Question: {question}\nCandidate paths:\n" + "\n\n".join(paths) + f"\n\nPath evaluation:\n{evaluation}",
        )
        scores = [int(x) for x in re.findall(r"(?:score\s*[:=]?\s*)(\d{1,3})", evaluation, re.I) if int(x) <= 100]
        score = max(scores, default=0)
        details.update({"reasoning_paths": paths, "path_evaluation": evaluation})
        return _confidence_adjusted(answer, score), details, float(score)

    # Self-RAG: critique evidence relevance, retrieve for the identified gap, then reflect in the verdict.
    critique = call_llm(
        "Critique the retrieved passages for relevance and sufficiency for this decision. "
        "Return: RELEVANCE (0-100), MISSING EVIDENCE, and a focused retrieval query.",
        f"Question: {question}\nRetrieved passages:\n" + "\n\n".join(docs),
    )
    query_match = re.search(r"(?:retrieval query|query)\s*:\s*(.+)", critique, re.I)
    revised_query = query_match.group(1).strip() if query_match else f"{question} {critique[:200]}"
    extra_docs = search_db(revised_query, n=3)
    answer = _judge(question, debate, docs + extra_docs)
    reflection = call_llm(
        "Self-critique the verdict for unsupported claims and missing evidence. Return a corrected verdict "
        "in the required VERDICT and CONFIDENCE format.",
        f"Question: {question}\nRetrieved evidence:\n" + "\n\n".join(docs + extra_docs) + f"\nDraft:\n{answer}",
    )
    match = re.search(r"RELEVANCE\s*[:=]\s*(\d{1,3})", critique, re.I)
    score = min(100, int(match.group(1))) if match else None
    details.update({"retrieval_critique": critique, "revised_query": revised_query,
                    "additional_documents": extra_docs, "self_critique": reflection})
    return _confidence_adjusted(reflection, score), details, score
