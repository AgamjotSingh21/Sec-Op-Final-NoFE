"""Create comparison and diagnostic charts for completed ablation runs."""

import argparse
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


BASE_DIR = Path(__file__).resolve().parent
METHOD_ORDER = ["cow", "cove", "cod", "tot", "self_consistency", "self_rag"]
METHOD_LABELS = {
    "cow": "CoW",
    "cove": "CoVe",
    "cod": "CoD",
    "tot": "ToT",
    "self_consistency": "Self-Consistency",
    "self_rag": "Self-RAG",
}
CLASSES = ["GO", "CONDITIONAL GO", "NO-GO"]
SIGNAL_LABELS = {
    "cow": "Mean workflow stage confidence (%)",
    "cove": "Evidence-supported checks (%)",
    "cod": "Concision proxy (higher = shorter) (%)",
    "tot": "Best path score (%)",
    "self_consistency": "Majority verdict agreement (%)",
    "self_rag": "Retrieved evidence relevance (%)",
}


def read_json(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_cow_stage_scores(assessment):
    """Accept only explicitly labelled retrieval/verification/synthesis scores."""
    if not isinstance(assessment, str):
        return None
    scores = {}
    for line in assessment.splitlines():
        cleaned = re.sub(r"[*_`#]", "", line).strip()
        match = re.match(
            r"^(?:\d+[.)]\s*)?(retrieval|verification|synthesis)(?:\s+stage)?\s*[:=\-]\s*(\d{1,3})\s*(?:%|/\s*100)?\s*$",
            cleaned,
            re.IGNORECASE,
        )
        if match and int(match.group(2)) <= 100:
            scores[match.group(1).lower()] = int(match.group(2))
    if set(scores) == {"retrieval", "verification", "synthesis"}:
        return scores
    return None


def load_results(root):
    comparison_path = root / "ablation_comparison.json"
    if not comparison_path.exists():
        raise FileNotFoundError(
            f"Ablation summary not found: {comparison_path}\n"
            "Run run_ablations.py before plotting."
        )
    summaries = read_json(comparison_path)
    results = {}
    for method in METHOD_ORDER:
        path = root / method / "evaluation_results.json"
        if method in summaries and path.exists():
            results[method] = read_json(path)
    if not results:
        raise FileNotFoundError(f"No case-level ablation results found under {root}")
    return summaries, results


def save_classification_chart(summaries, out):
    methods = [m for m in METHOD_ORDER if m in summaries]
    metrics = ["accuracy", "macro_f1", "weighted_f1"]
    titles = ["Accuracy", "Macro F1", "Weighted F1"]
    x = np.arange(len(methods))
    width = 0.24
    fig, ax = plt.subplots(figsize=(11, 5.5))
    for index, (metric, title) in enumerate(zip(metrics, titles)):
        values = [summaries[m].get(metric, 0) for m in methods]
        bars = ax.bar(x + (index - 1) * width, values, width, label=title)
        ax.bar_label(bars, fmt="%.2f", padding=2, fontsize=8)
    ax.set_xticks(x, [METHOD_LABELS[m] for m in methods], rotation=18, ha="right")
    ax.set_ylim(0, 1.16)
    ax.set_ylabel("Score (0–1)")
    ax.set_title("Ablation Classification Performance")
    ax.legend(ncols=3)
    ax.grid(axis="y", alpha=0.25)
    if min((summaries[m].get("total_cases", 0) for m in methods), default=0) < 30:
        ax.text(0.01, 0.98, "Small evaluation sample; treat differences as preliminary.",
                transform=ax.transAxes, va="top", fontsize=9, color="#8a3b12")
    fig.tight_layout()
    fig.savefig(out / "classification_comparison.png", dpi=220)
    plt.close(fig)


def save_f1_heatmap(summaries, out):
    methods = [m for m in METHOD_ORDER if m in summaries]
    matrix = np.array([
        [summaries[m].get("per_class", {}).get(label, {}).get("f1_score", 0)
         for label in CLASSES]
        for m in methods
    ])
    fig, ax = plt.subplots(figsize=(8.5, max(4.2, 0.65 * len(methods) + 1.5)))
    image = ax.imshow(matrix, cmap="YlGnBu", vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(len(CLASSES)), CLASSES, rotation=15, ha="right")
    ax.set_yticks(range(len(methods)), [METHOD_LABELS[m] for m in methods])
    ax.set_title("Per-Class F1 by Method")
    for row, method in enumerate(methods):
        for col, label in enumerate(CLASSES):
            item = summaries[method].get("per_class", {}).get(label, {})
            value = matrix[row, col]
            support = item.get("support", 0)
            ax.text(col, row, f"{value:.2f}\nn={support}", ha="center", va="center",
                    color="white" if value > 0.58 else "black", fontsize=8)
    fig.colorbar(image, ax=ax, label="F1 score")
    fig.tight_layout()
    fig.savefig(out / "per_class_f1.png", dpi=220)
    plt.close(fig)


def save_confusion_matrices(summaries, out):
    methods = [m for m in METHOD_ORDER if m in summaries]
    rows, cols = 2, 3
    fig, axes = plt.subplots(rows, cols, figsize=(13, 8))
    for index, ax in enumerate(axes.flat):
        if index >= len(methods):
            ax.axis("off")
            continue
        method = methods[index]
        raw = summaries[method].get("confusion_matrix", {})
        matrix = np.array([[raw.get(actual, {}).get(predicted, 0) for predicted in CLASSES]
                           for actual in CLASSES])
        image = ax.imshow(matrix, cmap="Blues", vmin=0)
        ax.set_title(METHOD_LABELS[method])
        ax.set_xticks(range(3), ["GO", "COND. GO", "NO-GO"], rotation=25, ha="right", fontsize=8)
        ax.set_yticks(range(3), ["GO", "COND. GO", "NO-GO"], fontsize=8)
        ax.set_xlabel("Predicted")
        ax.set_ylabel("Actual")
        for r in range(3):
            for c in range(3):
                ax.text(c, r, str(matrix[r, c]), ha="center", va="center", fontsize=9)
    fig.suptitle("Confusion Matrices (rows = actual, columns = predicted)")
    fig.tight_layout()
    fig.savefig(out / "confusion_matrices.png", dpi=220)
    plt.close(fig)


def save_calibration(summaries, out):
    methods = [m for m in METHOD_ORDER if m in summaries]
    fig, (reliability_ax, metric_ax) = plt.subplots(1, 2, figsize=(12, 5))
    reliability_ax.plot([0, 1], [0, 1], "--", color="black", label="Perfect calibration")
    for method in methods:
        bins = summaries[method].get("calibration_bin_details", [])
        points = [(b.get("average_confidence"), b.get("accuracy")) for b in bins
                  if b.get("count", 0) and b.get("average_confidence") is not None
                  and b.get("accuracy") is not None]
        if points:
            x, y = zip(*points)
            reliability_ax.plot(x, y, marker="o", label=METHOD_LABELS[method])
    reliability_ax.set(xlim=(0, 1), ylim=(0, 1), xlabel="Mean reported confidence",
                        ylabel="Observed verdict accuracy", title="Reliability Curves")
    reliability_ax.grid(alpha=0.25)
    reliability_ax.legend(fontsize=8)

    x = np.arange(len(methods))
    width = 0.36
    brier = [summaries[m].get("brier_score") for m in methods]
    ece = [summaries[m].get("ece") for m in methods]
    for offset, values, label in [(-width / 2, brier, "Brier"), (width / 2, ece, "ECE")]:
        indices = [i for i, value in enumerate(values) if value is not None]
        bars = metric_ax.bar([x[i] + offset for i in indices], [values[i] for i in indices],
                             width, label=label)
        metric_ax.bar_label(bars, fmt="%.2f", padding=2, fontsize=8)
    metric_ax.set_xticks(x, [METHOD_LABELS[m] for m in methods], rotation=25, ha="right")
    metric_ax.set_ylim(0, 1.15)
    metric_ax.set_ylabel("Error (lower is better)")
    metric_ax.set_title("Calibration Error Metrics")
    metric_ax.legend()
    metric_ax.grid(axis="y", alpha=0.25)
    if min((summaries[m].get("calibration_cases", 0) for m in methods), default=0) < 30:
        reliability_ax.text(0.03, 0.03, "Few cases: curve is descriptive only.",
                            transform=reliability_ax.transAxes, fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "confidence_calibration.png", dpi=220)
    plt.close(fig)


def save_runtime(summaries, results, out):
    methods = [m for m in METHOD_ORDER if m in results]
    fig, ax = plt.subplots(figsize=(10, 5.5))
    rng = np.random.default_rng(7)
    for index, method in enumerate(methods):
        values = [row.get("runtime_seconds") for row in results[method]
                  if isinstance(row.get("runtime_seconds"), (int, float))]
        minutes = np.array(values, dtype=float) / 60
        if len(minutes):
            jitter = rng.uniform(-0.08, 0.08, size=len(minutes))
            ax.scatter(index + jitter, minutes, alpha=0.75, s=35)
            mean = float(np.mean(minutes))
            ax.scatter(index, mean, marker="D", s=65, color="black", zorder=3,
                       label="Mean" if index == 0 else None)
            ax.annotate(f"{mean:.1f} min", (index, mean), xytext=(5, 5),
                        textcoords="offset points", fontsize=8)
    ax.set_xticks(range(len(methods)), [METHOD_LABELS[m] for m in methods], rotation=18, ha="right")
    ax.set_ylabel("Runtime per case (minutes)")
    ax.set_title("Ablation Runtime by Case (dots = cases, diamond = mean)")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "runtime_by_method.png", dpi=220)
    plt.close(fig)


def save_method_signals(results, out):
    methods = [m for m in METHOD_ORDER if m in results]
    fig, axes = plt.subplots(2, 3, figsize=(13, 8), sharey=True)
    cow_invalid = False
    for index, ax in enumerate(axes.flat):
        if index >= len(methods):
            ax.axis("off")
            continue
        method = methods[index]
        rows = results[method]
        if method == "cow":
            stage_means = []
            for row in rows:
                stages = parse_cow_stage_scores(
                    row.get("method_details", {}).get("workflow_stage_assessment")
                )
                if stages:
                    stage_means.append(float(np.mean(list(stages.values()))))
            cow_invalid = len(stage_means) != len(rows)
            values = [] if cow_invalid else stage_means
        else:
            values = [row.get("method_score") for row in rows
                      if isinstance(row.get("method_score"), (int, float))]

        if values:
            x = np.arange(len(values))
            ax.scatter(x, values, s=48, color="#2878B5", alpha=0.85)
            ax.axhline(float(np.mean(values)), color="#C44E52", linestyle="--",
                       label=f"Mean {np.mean(values):.1f}")
            ax.legend(fontsize=8, loc="best")
        elif method == "cow":
            ax.text(0.5, 0.53, "No valid labelled\nstage scores in saved run", ha="center",
                    va="center", transform=ax.transAxes, color="#9b2c2c", fontsize=9)
        ax.set_title(METHOD_LABELS[method])
        ax.set_xlabel("Case")
        ax.set_xticks(range(len(values)), [str(i + 1) for i in range(len(values))])
        ax.grid(axis="y", alpha=0.25)
        ax.set_ylim(0, 105)
        if index % 3 == 0:
            ax.set_ylabel(SIGNAL_LABELS[method])
    fig.suptitle("Method-Specific Signals (same range, different meanings; do not rank across methods)")
    fig.tight_layout()
    fig.savefig(out / "method_signal_by_case.png", dpi=220)
    plt.close(fig)
    if cow_invalid:
        print("Warning: CoW stage-score chart omitted saved values because the assessments were not "
              "labelled retrieval/verification/synthesis. The recorded CoW method score is unreliable.")


def main():
    parser = argparse.ArgumentParser(description="Plot completed reasoning and retrieval ablations.")
    parser.add_argument("--results-dir", default=str(BASE_DIR / "evaluation" / "ablation_results"))
    parser.add_argument("--output-dir", default="")
    args = parser.parse_args()
    root = Path(args.results_dir)
    out = Path(args.output_dir) if args.output_dir else root / "plots"
    summaries, results = load_results(root)
    out.mkdir(parents=True, exist_ok=True)

    save_classification_chart(summaries, out)
    save_f1_heatmap(summaries, out)
    save_confusion_matrices(summaries, out)
    save_calibration(summaries, out)
    save_runtime(summaries, results, out)
    save_method_signals(results, out)

    generated = sorted(out.glob("*.png"))
    print(f"Saved {len(generated)} ablation charts to {out}")
    for path in generated:
        print(f" - {path.name}")


if __name__ == "__main__":
    main()
