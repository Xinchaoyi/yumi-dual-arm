"""Local model calls for YuMi diagnostics and the tabletop workflow demo."""

import base64
import binascii
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from diagnosis_calibrator import CalibrationUnavailable, predict as calibrated_focus


MODEL_NAME = "Qwen3-VL-2B-Instruct"
MODEL_ENDPOINT = "http://127.0.0.1:8766"
MODE = f"llama.cpp:{MODEL_NAME}"
HTTP = build_opener(ProxyHandler({}))

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["ready", "clarify"]},
        "target_color": {"type": "string", "enum": ["red", "blue", "green", "unknown"]},
        "slot": {"type": "integer", "enum": [0, 1, 2, 3]},
        "detail": {"type": "string"},
    },
    "required": ["status", "target_color", "slot", "detail"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """你是双机械臂桌面仿真的视觉任务解析器。输入包括一张本次工位的俯视图和一条操作指令。
只完成单个零件到一个装配槽的选择。识别图中托盘零件的相对位置、形状和颜色，并结合指令确定目标。
托盘零件颜色是 red、blue、green 之一。槽位用图片中的数字 1、2、3 标记。
对于“最左”“最右”“中间”“三角形”等指代，从图片读出所指零件的颜色。不要从场景猜测固定摆放顺序。
仅当目标零件与目标槽都明确时输出 status=ready、对应 target_color 与整数 slot。
若指令歧义、缺少槽位、目标不可见、要求同时搬多个零件或超出仿真任务，输出 status=clarify、target_color=unknown、slot=0。
detail 用一句简短中文说明选择依据或需要澄清的内容。只返回符合 schema 的 JSON 对象。"""

FOCUSES = {"force", "position", "timing", "joints"}
METHOD_TERMS = {
    "ignore": ("忽略时延", "忽略延迟", "未补偿", "不补偿", "ignore"),
    "pad": ("等化", "等时延", "补齐时延", "补齐延迟", "pad"),
    "async": ("异步", "不同步补偿", "async"),
    "all": ("三种", "全部策略", "所有策略", "all methods"),
}
FOCUS_TERMS = {
    "force": ("模型内力", "内力", "峰值力", "拉扯", "受力", "牛顿", "force"),
    "position": ("位移", "跟踪误差", "负载位置", "阶跃", "rmse", "position"),
    "timing": ("往返", "通信耗时", "消息耗时", "采样周期", "采样间隔", "rtt", "timing"),
    "joints": ("关节", "第七轴", "轴7", "轴角", "末端坐标", "肘部", "tf", "joints"),
}

DIAGNOSTIC_PROMPT = """为 ABB YuMi 的 ROS 2 仿真网页选择一个只读诊断视图。
method：ignore=忽略时延，pad=等化时延，async=异步补偿，all=比较全部或未指定。
focus：force=模型内力和载荷，position=负载位置、阶跃和跟踪误差，timing=消息往返和采样时间，joints=关节角和末端坐标。
读取末尾的用户请求，返回一个含 method 和 focus 的 JSON 对象。"""


class ModelUnavailable(RuntimeError):
    """The local inference process is unavailable or returned no valid task."""


def health():
    """Return the readiness of the local vision-language service."""
    try:
        with HTTP.open(f"{MODEL_ENDPOINT}/health", timeout=1) as response:
            return json.load(response).get("status") == "ok"
    except (OSError, ValueError):
        return False


def _validate_image(image):
    header = "data:image/png;base64,"
    if not isinstance(image, str) or not image.startswith(header) or len(image) > 3_000_000:
        raise ValueError("需要一张当前工位的 PNG 观测图。")
    try:
        decoded = base64.b64decode(image[len(header):], validate=True)
    except binascii.Error as error:
        raise ValueError("观测图的编码无效。") from error
    if not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("观测图必须为 PNG。")


def _instruction(payload):
    instruction = payload.get("instruction")
    if not isinstance(instruction, str) or not 1 <= len(instruction.strip()) <= 300:
        raise ValueError("请输入 1 到 300 字的任务指令。")
    return instruction.strip()


def _complete(system, content, schema_name, schema):
    messages = [{"role": "user", "content": content}]
    if system:
        messages.insert(0, {"role": "system", "content": system})
    request_body = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 200,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        },
    }
    request = Request(
        f"{MODEL_ENDPOINT}/v1/chat/completions",
        data=json.dumps(request_body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with HTTP.open(request, timeout=55) as response:
            result = json.load(response)
    except HTTPError as error:
        message = f"视觉语言服务返回 HTTP {error.code}。"
        raise ModelUnavailable(message) from error
    except (URLError, OSError) as error:
        raise ModelUnavailable("本地视觉语言服务暂无响应。") from error
    try:
        choice = result["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ModelUnavailable("输出达到长度上限。")
        output = json.loads(choice["message"]["content"])
    except (TypeError, KeyError, IndexError, json.JSONDecodeError) as error:
        raise ModelUnavailable("视觉语言模型的输出无法解析。") from error
    if not isinstance(output, dict):
        raise ModelUnavailable("视觉语言模型未返回结构化对象。")
    return output, round(1000 * (time.perf_counter() - started))


def plan(payload):
    """Resolve the instruction against the camera image and validate the output."""
    instruction = _instruction(payload)
    image = payload.get("image")
    _validate_image(image)
    content = [
        {"type": "image_url", "image_url": {"url": image}},
        {"type": "text", "text": f"操作指令：{instruction}"},
    ]
    output, elapsed = _complete(SYSTEM_PROMPT, content, "vla_task", PLAN_SCHEMA)
    status, color, slot, detail = (
        output.get(k) for k in ("status", "target_color", "slot", "detail")
    )
    if not isinstance(detail, str):
        raise ModelUnavailable("模型未提供有效的选择说明。")
    if status == "clarify" and color == "unknown" and slot == 0:
        raise ValueError(f"模型请求澄清：{detail[:180]}")
    if (
        status != "ready" or not isinstance(color, str) or color not in {"red", "blue", "green"}
        or type(slot) is not int or slot not in {1, 2, 3}
    ):
        raise ValueError("模型未提供可执行的单零件装配计划。")
    return {
        "target_color": color,
        "slot": slot,
        "detail": detail[:200],
        "mode": MODE,
        "inference_ms": elapsed,
    }


def diagnose(payload):
    """Route a debug question to one recorded metric without touching the VM."""
    instruction = _instruction(payload)
    normalized = instruction.casefold()
    mentioned_methods = {
        label for label, terms in METHOD_TERMS.items() if any(term in normalized for term in terms)
    }
    mentioned_focuses = {
        label for label, terms in FOCUS_TERMS.items() if any(term in normalized for term in terms)
    }
    if len(mentioned_methods) > 1:
        mentioned_methods = {"all"}
    method_choices = mentioned_methods or {"all"}
    focus_choices = mentioned_focuses if len(mentioned_focuses) == 1 else FOCUSES
    calibrated = None
    if len(focus_choices) > 1:
        try:
            calibrated = calibrated_focus(instruction)
        except CalibrationUnavailable:
            # Preserve the original JSON-grammar route when scores or weights are unavailable.
            pass
    if calibrated is None:
        schema = {
            "type": "object",
            "properties": {
                "method": {"type": "string", "enum": sorted(method_choices)},
                "focus": {"type": "string", "enum": sorted(focus_choices)},
            },
            "required": ["method", "focus"],
            "additionalProperties": False,
        }
        output, elapsed = _complete(
            None, f"{DIAGNOSTIC_PROMPT}\n用户请求：{instruction}", "yumi_diagnostic", schema
        )
        method, focus = output.get("method"), output.get("focus")
        route = "json"
    else:
        method = next(iter(method_choices))
        focus, elapsed = calibrated["focus"], calibrated["inference_ms"]
        route = "calibrated"
    if (
        not isinstance(method, str) or method not in method_choices
        or not isinstance(focus, str) or focus not in focus_choices
    ):
        raise ModelUnavailable("模型未返回可用的诊断视图。")
    labels = {
        "ignore": "忽略时延", "pad": "等化时延", "async": "异步补偿", "all": "三种策略",
        "force": "模型内力", "position": "负载位置", "timing": "消息时序", "joints": "关节与坐标",
    }
    return {
        "method": method,
        "focus": focus,
        "detail": f"已选择{labels[method]}的{labels[focus]}视图。",
        "mode": MODE,
        "inference_ms": elapsed,
        "route": route,
        "explicit_constraints": sorted(
            field for field, matches in (("method", mentioned_methods), ("focus", mentioned_focuses))
            if len(matches) == 1
        ),
        "defaulted_method": not mentioned_methods,
    }
