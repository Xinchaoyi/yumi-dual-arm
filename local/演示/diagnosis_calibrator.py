"""Frozen Qwen log-probability features with a trained diagnostic readout."""

import json
import math
from pathlib import Path
import time
from urllib.request import ProxyHandler, Request, build_opener


LABELS = ("force", "position", "timing", "joints")
LETTERS = ("A", "B", "C", "D")
TOKEN_IDS = (32, 33, 34, 35)
MODEL = "Qwen3-VL-2B-Instruct"
FEATURE_VERSION = "qwen3-vl-yumi-letters-v1"
ENDPOINT = "http://127.0.0.1:8766/v1/chat/completions"
ARTIFACT_DIR = Path(__file__).resolve().parent / "diagnostic_calibration"
PARAMETERS = ARTIFACT_DIR / "parameters.json"
HTTP = build_opener(ProxyHandler({}))
PROMPT = """为 ABB YuMi 双臂试验选择一个诊断视图。只输出一个大写字母。
A 拟合模型内力、双臂受力及峰值力。
B 负载位移、阶跃响应及跟踪误差。
C 消息往返、实际采样及通信时序。
D 关节角度、轴位形及夹爪基座坐标。
请求：{instruction}
字母："""


class CalibrationUnavailable(RuntimeError):
    """The calibrated route could not produce a supported prediction."""


def logprob_features(instruction):
    """Return four finite single-token log probabilities from the local model."""
    if not isinstance(instruction, str) or not 1 <= len(instruction.strip()) <= 300:
        raise ValueError("请输入 1 到 300 字的诊断请求。")

    # Give all four candidate tokens the same additive logit boost, so their
    # pairwise log odds are preserved while unneeded tokens seldom crowd them out.
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT.format(instruction=instruction.strip())}],
        "temperature": 0,
        "max_tokens": 1,
        "logprobs": True,
        "top_logprobs": 16,
        "logit_bias": {str(token): 20 for token in TOKEN_IDS},
    }
    request = Request(
        ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with HTTP.open(request, timeout=12) as response:
            body = json.load(response)
        if body["model"] != MODEL:
            raise CalibrationUnavailable("当前模型与校准使用的模型不同。")
        records = body["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
        raw = {record["token"]: float(record["logprob"]) for record in records}
        values = tuple(raw[token] for token in LETTERS)
    except (OSError, TypeError, KeyError, IndexError, ValueError) as error:
        raise CalibrationUnavailable("视觉语言服务没有返回完整的诊断类别分数。") from error
    if not all(math.isfinite(value) for value in values):
        raise CalibrationUnavailable("四类诊断分数中存在无效数值。")
    return values


def _parameters():
    try:
        params = json.loads(PARAMETERS.read_text(encoding="utf-8"))
        if (
            params["schema_version"] != 1
            or params["feature_version"] != FEATURE_VERSION
            or tuple(params["labels"]) != LABELS
        ):
            raise ValueError("parameter schema mismatch")
        scale = float(params["feature_scale"])
        weights = tuple(tuple(map(float, row)) for row in params["weights"])
        bias = tuple(map(float, params["bias"]))
        if (
            not math.isfinite(scale)
            or scale <= 0
            or len(weights) != 4
            or any(len(row) != 4 for row in weights)
            or len(bias) != 4
            or not all(math.isfinite(x) for row in weights for x in row)
            or not all(math.isfinite(x) for x in bias)
        ):
            raise ValueError("invalid calibration coefficients")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise CalibrationUnavailable("缺少可用的诊断校准参数。") from error
    return scale, weights, bias


def predict(instruction):
    """Score a read-only diagnostic request with the calibrated affine head."""
    started = time.perf_counter()
    scale, weights, bias = _parameters()
    scores = logprob_features(instruction)
    average = sum(scores) / len(scores)
    features = tuple((value - average) / scale for value in scores)
    logits = tuple(
        bias[column] + sum(value * row[column] for value, row in zip(features, weights))
        for column in range(4)
    )
    choice = max(range(4), key=logits.__getitem__)
    confidence = 1 / sum(math.exp(value - logits[choice]) for value in logits)
    return {
        "focus": LABELS[choice],
        "confidence": confidence,
        "inference_ms": round(1000 * (time.perf_counter() - started)),
    }
