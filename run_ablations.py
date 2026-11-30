"""Run the reasoning-method ablations on the existing held-out evaluation set."""

import argparse
import csv
import json
import time
from pathlib import Path

from ablation_methods import METHODS, run_method
from evaluate_model import (
    OUTCOME_TO_VERDICT,
    calculate_calibration,
    calculate_classification_metrics,
    make_question,
    parse_confidence,
    parse_verdict,
)


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)


def evaluate_method(method, records, output_dir, samples):
    results = []
    start = time.perf_counter()
    for index, record in enumerate(records, 1):
        expected = OUTCOME_TO_VERDICT.get(record.get("Outcome"), "UNKNOWN")
        question = make_question(record)
        case_start = time.perf_counter()
        error = ""
        try:
            answer, details, method_score = run_method(method, question, samples=samples)
            predicted = parse_verdict(answer)
            confidence = parse_confidence(answer)
        except Exception as exc:
            answer, details, method_score = "", {"method": method}, None
            predicted, confidence, error = "ERROR", None, str(exc)
        runtime = time.perf_counter() - case_start
        results.append({
            "decision_id": record.get("Decision_ID", ""),
            "company": record.get("Company", ""),
            "domain": record.get("Domain", ""),
            "expected_verdict": expected,
            "predicted_verdict": predicted,
            "correct": predicted == expected,
            "confidence": confidence,
            "method_score": method_score,
            "runtime_seconds": round(runtime, 3),
            "error": error,
            "question": question,
            "model_answer": answer,
            "method_details": details,
        })
        print(f"{method}: case {index}/{len(records)} predicted={predicted} score={method_score} runtime={runtime:.1f}s")

    elapsed = time.perf_counter() - start
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "evaluation_results.json"
    csv_path = output_dir / "evaluation_results.csv"
    summary_path = output_dir / "evaluation_summary.json"
    write_json(json_path, results)
    csv_rows = [{**row, "method_details": json.dumps(row["method_details"], ensure_ascii=False)} for row in results]
    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0]))
        writer.writeheader()
        writer.writerows(csv_rows)

    scores = [r["method_score"] for r in results if r["method_score"] is not None]
    runtimes = [r["runtime_seconds"] for r in results]
    correct = sum(r["correct"] for r in results)
    summary = {
        "method": method,
        "total_cases": len(results),
        "correct_cases": correct,
        "accuracy": round(correct / len(results), 4) if results else 0,
        "average_method_score": round(sum(scores) / len(scores), 4) if scores else None,
        "average_runtime_seconds": round(sum(runtimes) / len(runtimes), 3) if runtimes else 0,
        "total_evaluation_runtime_seconds": round(elapsed, 3),
        **calculate_classification_metrics(results),
        **calculate_calibration(results),
    }
    write_json(summary_path, summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description="Run reasoning and retrieval ablations.")
    parser.add_argument("--eval-cases", default="evaluation/eval_cases.json")
    parser.add_argument("--output-dir", default="evaluation/ablation_results")
    parser.add_argument("--method", choices=("all", *METHODS), default="all")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--samples", type=int, default=3,
                        help="Number of complete runs for self-consistency (minimum 2).")
    args = parser.parse_args()
    records = load_json(Path(args.eval_cases))
    if args.limit:
        records = records[:args.limit]
    if not records:
        parser.error("No evaluation cases were found.")

    selected = METHODS if args.method == "all" else (args.method,)
    root = Path(args.output_dir)
    comparison = {}
    for method in selected:
        comparison[method] = evaluate_method(method, records, root / method, args.samples)
    write_json(root / "ablation_comparison.json", comparison)
    print(f"Ablation summaries: {root / 'ablation_comparison.json'}")


if __name__ == "__main__":
    main()
