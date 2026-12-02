"""Train and evaluate the YuMi diagnostic head on local Qwen log probabilities."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import time

import numpy as np

from diagnosis_calibrator import (
    ARTIFACT_DIR, ENDPOINT, FEATURE_VERSION, LABELS, MODEL, PARAMETERS,
    logprob_features,
)


def read_corpus(path):
    raw = path.read_bytes()
    samples = [json.loads(line) for line in raw.splitlines() if line.strip()]
    ids = {row["id"] for row in samples}
    prompts = {row["instruction"].strip() for row in samples}
    counts = Counter((row["split"], row["focus"]) for row in samples)
    if len(ids) != len(samples) or len(prompts) != len(samples):
        raise ValueError("Duplicate sample IDs or prompt text")
    for split in ("train", "held_out"):
        sizes = [counts[split, label] for label in LABELS]
        if not sizes[0] or len(set(sizes)) != 1:
            raise ValueError(f"Empty or unbalanced {split} split")
    if set(counts) != {(split, label) for split in ("train", "held_out") for label in LABELS}:
        raise ValueError("Unexpected data split or focus label")
    return samples, hashlib.sha256(raw).hexdigest()


def collect_features(samples):
    logprobs = []
    latencies = []
    for number, sample in enumerate(samples, start=1):
        started = time.perf_counter()
        logprobs.append(logprob_features(sample["instruction"]))
        latencies.append(1000 * (time.perf_counter() - started))
        if number % 12 == 0 or number == len(samples):
            print(f"Local Qwen collected {number}/{len(samples)} samples", flush=True)
    logits = np.asarray(logprobs, dtype=float)
    if logits.shape != (len(samples), len(LABELS)) or not np.isfinite(logits).all():
        raise ValueError("Incomplete or nonfinite feature matrix")
    return logits, np.asarray(latencies)


def softmax(scores):
    residual = scores - np.max(scores, axis=1, keepdims=True)
    exp = np.exp(residual)
    return exp / np.sum(exp, axis=1, keepdims=True)


def train(features, target, scale, iterations, learning_rate, ridge):
    # Start at the identity in raw log-probability coordinates.
    start = np.eye(len(LABELS)) * scale
    weights = start.copy()
    bias = np.zeros(len(LABELS))
    one_hot = np.eye(len(LABELS))[target]
    for _ in range(iterations):
        residual = (softmax(features @ weights + bias) - one_hot) / len(features)
        gradient = features.T @ residual + ridge * (weights - start)
        weights -= learning_rate * gradient
        bias -= learning_rate * residual.sum(axis=0)
    return weights, bias


def describe(probabilities, target):
    choice = probabilities.argmax(axis=1)
    matrix = np.zeros((len(LABELS), len(LABELS)), dtype=int)
    np.add.at(matrix, (target, choice), 1)
    true_probability = np.clip(probabilities[np.arange(len(target)), target], 1e-15, 1)
    f1 = 2 * np.diag(matrix) / np.maximum(matrix.sum(axis=0) + matrix.sum(axis=1), 1)
    return {
        "correct": int((choice == target).sum()),
        "accuracy": float(np.mean(choice == target)),
        "macro_f1": float(f1.mean()),
        "cross_entropy": float(np.mean(-np.log(true_probability))),
        "confusion_actual_rows_predicted_columns": matrix.tolist(),
    }


def write_json(path, payload):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ARTIFACT_DIR / "corpus.jsonl")
    parser.add_argument("--steps", type=int, default=650)
    parser.add_argument("--learning-rate", type=float, default=0.15)
    parser.add_argument("--ridge", type=float, default=0.018)
    args = parser.parse_args()
    if args.steps < 1 or not 0 < args.learning_rate <= 1 or not 0 <= args.ridge <= 1:
        parser.error("Use a positive training step count and valid learning rate and ridge.")

    samples, digest = read_corpus(args.corpus)
    raw, latencies = collect_features(samples)
    labels = np.array([LABELS.index(example["focus"]) for example in samples])
    training = np.array([example["split"] == "train" for example in samples])
    centered = raw - raw.mean(axis=1, keepdims=True)
    scale = max(1.0, float(np.sqrt(np.mean(centered[training] ** 2))))
    features = centered / scale

    started = time.perf_counter()
    weights, bias = train(features[training], labels[training], scale,
                          args.steps, args.learning_rate, args.ridge)
    fit_ms = 1000 * (time.perf_counter() - started)
    original = softmax(centered)
    adapted = softmax(features @ weights + bias)
    parameters = {
        "schema_version": 1,
        "feature_version": FEATURE_VERSION,
        "model": MODEL,
        "labels": LABELS,
        "feature_scale": scale,
        "weights": weights.tolist(),
        "bias": bias.tolist(),
    }
    saved_rows = []
    for index, sample in enumerate(samples):
        original_class = int(original[index].argmax())
        adapted_class = int(adapted[index].argmax())
        saved_rows.append({
            **sample,
            "feature_logprobs": raw[index].tolist(),
            "raw_focus": LABELS[original_class],
            "adapted_focus": LABELS[adapted_class],
            "adapted_confidence": float(adapted[index, adapted_class]),
            "feature_ms": float(latencies[index]),
        })

    scores = {
        "scope": "Chinese read-only YuMi diagnostic focus routing",
        "feature_model": MODEL,
        "feature_version": FEATURE_VERSION,
        "endpoint": ENDPOINT,
        "base_model_parameters_trained": 0,
        "trained_parameters": int(weights.size + bias.size),
        "objective": "cross entropy + ridge squared distance from identity head",
        "steps": args.steps,
        "learning_rate": args.learning_rate,
        "ridge": args.ridge,
        "corpus_sha256": digest,
        "labels": LABELS,
        "samples": len(samples),
        "head_fit_ms": fit_ms,
        "features_ms_p50": float(np.median(latencies)),
        "features_ms_p95": float(np.percentile(latencies, 95)),
    }
    for name, mask in (("train", training), ("held_out", ~training)):
        scores[name] = {
            "samples": int(mask.sum()),
            "feature_ms_p50": float(np.median(latencies[mask])),
            "feature_ms_p95": float(np.percentile(latencies[mask], 95)),
            "raw": describe(original[mask], labels[mask]),
            "adapted": describe(adapted[mask], labels[mask]),
        }

    ARTIFACT_DIR.mkdir(exist_ok=True)
    write_json(ARTIFACT_DIR / "predictions.json", saved_rows)
    write_json(ARTIFACT_DIR / "evaluation.json", scores)
    write_json(PARAMETERS, parameters)
    print(json.dumps(scores, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
