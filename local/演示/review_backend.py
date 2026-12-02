"""Second-model selection of diagnostics supported by a YuMi trace."""

import json
import math
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


REVIEW_MODEL = "Qwen2.5-3B-Instruct"
REVIEW_URL = "http://127.0.0.1:8768"
HTTP = build_opener(ProxyHandler({}))
METHODS = {"ignore": "忽略时延", "pad": "等化时延", "async": "异步补偿"}
FOCUSES = {"force": "模型内力", "position": "负载位置", "timing": "消息时序",
           "joints": "关节与坐标", "measurements": "参数测量清单"}
LIMITATION = "适用范围为当前仿真记录。内力是模型输出，ROS 往返统计也需与注入输入时延分别判读。"
CHECKS = {
    "delay": "回查左右指令队列的延迟步数，并用模型采样周期换算各通道的注入时延。",
    "force": "对齐内力峰值与两臂指令生效时间，检查相对作用是否集中在快慢通道错开时。",
    "position": "查看上升段、最大偏差和末段，并用同一参考位移及同一窗口复算 RMSE。",
    "tradeoff": "把位移 RMSE 和峰值内力放在一起选策略，再用相同目标与时延配置复核。",
    "sample": "移动回放游标对照前后采样，分辨当前样本、整段峰值和整段统计。",
    "timing": "核对原虚拟机运行中的往返与实际采样间隔，再与模型时延步数分开对照。",
    "fresh": "需要逐帧消息耗时时，复跑 Ubuntu 原工程并刷新调试台，按同一轮 CSV 排查。",
    "axis": "按左右臂和关节名称核对弧度、轴序和方向，再在三维回放中逐帧检查。",
    "tf": "核对 TF 查询用的基座、末端链接与采样时刻，区分关节角和末端坐标。",
    "hardware": "在实验台同步记录两侧夹具的力与力矩、实际 TCP、关节力矩及控制器状态。",
    "distance": "按真实工装和负载建立碰撞模型，并记录全轨迹最小距离与联锁事件。",
}
MEASUREMENT_CHECKS = {
    "sampling": ["delay", "sample"],
    "commands": ["delay", "force"],
    "tracking": ["position", "tradeoff"],
    "force": ["force", "tradeoff"],
    "timing": ["timing", "fresh"],
    "joints": ["axis", "tf"],
    "limitations": ["hardware", "distance", "fresh", "tf"],
}


class ReviewUnavailable(RuntimeError):
    """The independent interpretation model could not complete a review."""


def validate_request(data):
    if not isinstance(data, dict):
        raise ValueError("请输入有效的复核请求。")
    question = data.get("instruction")
    method, focus, sample = (data.get(key) for key in ("method", "focus", "sample"))
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 160:
        raise ValueError("请输入 1 到 160 字的复核问题。")
    if not isinstance(method, str) or method not in {"all", *METHODS}:
        raise ValueError("请选择有效的控制策略。")
    if not isinstance(focus, str) or focus not in FOCUSES:
        raise ValueError("请选择有效的复核指标。")
    if type(sample) is not int or sample < 0:
        raise ValueError("请选择有效的记录样本。")
    return {"instruction": question.strip(), "method": method, "focus": focus, "sample": sample}


def _fixed(value, units, precision=3):
    if type(value) not in (int, float) or not math.isfinite(value):
        return "无记录"
    if value and abs(value) < 0.5 * 10 ** (-precision):
        return f"{value:.2e} {units}".strip()
    return f"{value:.{precision}f} {units}".strip()


def _make_choices(payload, record):
    selected = tuple(METHODS) if payload["method"] == "all" else (payload["method"],)
    sample = payload["sample"]
    focus = payload["focus"]
    summary = record["summary"]
    source = record["trace_source"]
    summary_source = "本次虚拟机运行摘要" if record["source"] == "live" else "已有虚拟机运行摘要"
    rows = {
        method: next((r for r in record["trace"][method] if r.get("sample") == sample), None)
        for method in selected
    }
    if any(row is None for row in rows.values()):
        raise ValueError("当前记录没有选定样本，请刷新记录并重新选择。")
    stats = summary["methods"]
    evidence = {}
    choices = {}

    def add(key, label, value, origin):
        evidence[key] = {"label": label, "value": value, "source": origin}

    def pick(key, text, refs, next_checks):
        choices[key] = {"conclusion": text, "evidence": refs, "checks": next_checks}

    if focus in {"force", "position"}:
        add("window", "模型时间", _fixed(next(iter(rows.values()))["model_time_s"], "s"), source)
        snapshots, peaks, errors = [], [], []
        for method in selected:
            title = METHODS[method]
            field, units, scale = ("F_N", "N", 1) if focus == "force" else ("p_o_m", "mm", 1000)
            key = "sample_" + method
            add(key, f"{title} · 当前样本", _fixed(rows[method][field] * scale, units), source)
            snapshots.append(key)
            add("peak_" + method, f"{title} · 峰值内力", _fixed(stats[method]["peak_force_N"], "N"), summary_source)
            add("rmse_" + method, f"{title} · 位移 RMSE", _fixed(stats[method]["rmse_mm"], "mm"), summary_source)
            peaks.append("peak_" + method)
            errors.append("rmse_" + method)
        pick("current_sample", f"当前切片显示选定时刻的{FOCUSES[focus]}。要解释整体性能，还应对照完整曲线。",
             ["window", *snapshots], ["sample", "force" if focus == "force" else "position"])
        if len(selected) > 1:
            best_force = min(selected, key=lambda key: stats[key]["peak_force_N"])
            best_error = min(selected, key=lambda key: stats[key]["rmse_mm"])
            pick("tradeoff",
                 f"本算例中，{METHODS[best_error]}的位移 RMSE 最小，{METHODS[best_force]}的峰值内力最小。"
                 "比较策略时应同时考虑跟踪与受力。",
                 ["rmse_" + best_error, "peak_" + best_error, "peak_" + best_force, "rmse_" + best_force],
                 ["tradeoff", "delay", "force"])
            pick("force_peaks", f"就整段记录的峰值内力而言，{METHODS[best_force]}的值最小。"
                 "排查受力时应回到峰值附近，检查两侧指令到达是否错开。",
                 peaks, ["force", "delay", "sample"])
            pick("tracking", f"就整段记录的位移追踪而言，{METHODS[best_error]}的 RMSE 最小。"
                 "应核对参考位移与统一评价窗口。",
                 errors, ["position", "tradeoff", "sample"])
        else:
            pick("whole_run", f"{METHODS[selected[0]]}的峰值内力与位移误差分别描述受力极值和整段位置表现。",
                 peaks + errors, ["force", "position", "sample"])
    elif focus == "timing":
        delays, rtts = [], []
        for method, row in rows.items():
            if "h_L" in row and "h_R" in row:
                key = "delay_" + method
                left, right = _fixed(row["h_L"], "步", 0), _fixed(row["h_R"], "步", 0)
                add(key, f"{METHODS[method]} · 左 / 右注入时延", f"{left} / {right}", source)
                delays.append(key)
            if "round_trip_ms" in row:
                key = "rtt_" + method
                add(key, f"{METHODS[method]} · 当前 ROS 往返", _fixed(row["round_trip_ms"], "ms"), source)
                rtts.append(key)
        add("rtt_median", "ROS 往返中位数", _fixed(summary.get("round_trip_median_ms"), "ms"), summary_source)
        add("rtt_max", "ROS 往返最大值", _fixed(summary.get("round_trip_max_ms"), "ms"), summary_source)
        pick("wall_clock_split", "输入队列的等待步数刻画模型中的控制时延，消息往返描述 ROS 节点交换。"
             "两者对应不同的检查环节。", ["rtt_median", "rtt_max", *delays], ["delay", "timing"])
        if rtts:
            pick("current_rtt", "当前采样记录含逐帧 ROS 往返值。可对齐同一运行的采样序号继续定位。",
                 rtts, ["timing", "sample"])
        else:
            pick("rtt_missing", "当前轨迹没有逐帧 ROS 往返值。页面所示往返统计来自虚拟机运行摘要。",
                 ["rtt_median", "rtt_max"], ["fresh", "timing"])
    else:
        pose = summary.get("tips", {})
        tips, axes = [], []
        for side, side_name in (("l", "左"), ("r", "右")):
            tip = pose.get(f"gripper_{side}_base")
            if isinstance(tip, list) and len(tip) == 3:
                key = "tip_" + side
                add(key, side_name + "爪基座 · 末值", "(" + ", ".join(_fixed(v, "") for v in tip) + ") m", summary_source)
                tips.append(key)
            for method, row in rows.items():
                field = f"yumi_joint_7_{side}"
                if field in row:
                    key = f"axis_{side}_{method}"
                    add(key, f"{METHODS[method]} · {side_name}臂第七轴", _fixed(row[field], "rad"), source)
                    axes.append(key)
        add("axis_count", "机械臂关节数", _fixed(summary.get("arm_joints"), "轴", 0), summary_source)
        pick("axis_order", "当前样本可用于逐帧核对左右机械臂的第七轴角度及关节映射。",
             ["axis_count", *axes[:4]], ["axis", "sample", "tf"])
        pick("end_frame", "夹爪基座末值是相对模型基座的 TF 平移。核对目标时还要检查末端链接与工具中心点的偏置。",
             tips or ["axis_count"], ["tf", "axis"])
    return evidence, choices


def _measurement_choices(catalog):
    evidence, choices = {}, {}
    defaults = []
    for group in catalog["groups"]:
        group_id = group["id"]
        keys = []
        for index, row in enumerate(group["rows"], 1):
            key = f"{group_id}_{index}"
            parameter = row["parameter"]
            value = row["value"]
            evidence[key] = {
                "label": parameter,
                "value": f"{value} {row['unit']}".strip() if value is not None else "待测",
                "source": f"{row['source']} · {row['status']}",
            }
            keys.append(key)
        if not keys:
            continue
        reference = next((key for key in keys if evidence[key]["value"] != "待测"), keys[0])
        defaults.append(reference)
        choices[group_id] = {
            "conclusion": f"本次优先核对{group['title']}。参数清单给出了每项数值及来源，可以按所选策略追查。",
            "evidence": keys,
            "checks": MEASUREMENT_CHECKS[group_id],
        }
    missing = sum(row["value"] == "待测" for row in evidence.values())
    count = len(evidence)
    evidence["coverage"] = {"label": "复核用参数（含当前采样）", "value": f"{count - missing} / {count} 项",
                            "source": "当前日志字段与参数定义"}
    evidence["remaining"] = {"label": "复核待测（含当前采样）", "value": f"{missing} 项", "source": "参数清单"}
    hardware_refs = choices.get("limitations", {}).get("evidence", [])[:2]
    choices["overview"] = {
        "conclusion": "先核对两路时延和实际交付输入，再比较位移、内力与关节轨迹。"
                      "对缺项按清单补采传感和碰撞数据。",
        "evidence": ["coverage", "remaining", *hardware_refs, *defaults],
        "checks": ["delay", "tradeoff", "hardware"],
    }
    return evidence, choices


def _select(payload, record, evidence, choices):
    measurement_review = payload["focus"] == "measurements"
    options = {
        key: {"说明": choice["conclusion"], "可用检查项": choice["checks"]}
        for key, choice in choices.items()
    }
    checks = sorted({check for choice in choices.values() for check in choice["checks"]})
    schema = {
        "type": "object",
        "properties": {
            "finding": {"type": "string", "enum": list(options)},
            "first_check": {"type": "string", "enum": checks},
        },
        "required": ["finding", "first_check"],
        "additionalProperties": False,
    }
    if measurement_review:
        schema["properties"]["metric"] = {"type": "string", "enum": list(evidence)}
        schema["required"].append("metric")
    context = {
        "用户问题": payload["instruction"],
        "当前视图": FOCUSES[payload["focus"]],
        "控制策略": METHODS.get(payload["method"], "全部"),
        "样本": payload["sample"],
        "记录": record["run"],
        "可用证据": (
            {key: [row["label"], row["value"]] for key, row in evidence.items()}
            if measurement_review else evidence
        ),
        "诊断选项": options,
        "排查选项": {key: CHECKS[key] for key in checks},
    }
    prompt = (
        "你是 ABB YuMi 仿真记录的第二阶段技术复核模型。"
        "根据已给的证据为当前问题挑一个最贴合的诊断选项 finding，"
        "再在该选项允许的检查项里挑一个首要步骤 first_check。"
        "如果问题问哪个策略更好、或提到跟踪与受力的差别，优先比较整体指标。"
        "若问题指当前帧或当前点，优先选择当前样本。"
        "需要区分输入时延与 ROS 往返时选 wall_clock_split，查询缺失的逐帧往返时选 rtt_missing。"
        "对参数清单问题，判断所问的参数组。询问总体覆盖率时选 overview。"
        "若 JSON 要求 metric，选同一参数组内最相关的证据编号。"
        "只返回键和值，不添加数值、指令或额外解释。以下是本次数据：\n"
        + json.dumps(context, ensure_ascii=False)
    )
    request = Request(
        f"{REVIEW_URL}/v1/chat/completions",
        data=json.dumps({
            "model": REVIEW_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 100,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "yumi_review", "strict": True, "schema": schema},
            },
        }, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with HTTP.open(request, timeout=30) as response:
            result = json.load(response)
        if result.get("model") != REVIEW_MODEL:
            raise ReviewUnavailable("复核服务加载了其他模型，请核对启动参数。")
        answer = result["choices"][0]
        if answer.get("finish_reason") == "length":
            raise ValueError("response truncated")
        selected = json.loads(answer["message"]["content"])
        choice = choices[selected["finding"]]
        first = selected["first_check"]
        remaining = choice["checks"]
        order = [first, *(check for check in remaining if check != first)] if first in remaining else remaining
        refs = choice["evidence"]
        if measurement_review:
            metric = selected["metric"]
            if metric in refs:
                refs = [metric, *(key for key in refs if key != metric)]
            refs = refs[:5]
    except HTTPError as error:
        raise ReviewUnavailable(f"第二模型服务返回 HTTP {error.code}。") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ReviewUnavailable("第二模型暂不可用，请运行一键启动脚本后重试。") from error
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise ReviewUnavailable("第二模型未返回有效的复核选项，请重试。") from error
    return {
        "model": REVIEW_MODEL,
        "inference_ms": round(1000 * (time.perf_counter() - started)),
        "conclusion": choice["conclusion"],
        "evidence": [evidence[key] for key in dict.fromkeys(refs)],
        "checks": [CHECKS[key] for key in order[:2]],
        "limitation": LIMITATION,
        "run": record["run"],
        "finding": selected["finding"],
    }


def _requested_finding(focus, question, sample):
    question = question.casefold()
    if focus == "measurements":
        if any(term in question for term in ("哪些量可以验证", "总体覆盖", "列出所有测量参数")):
            return "overview"
        if any(term in question for term in ("限幅", "交付输入", "生成指令", "实际收到的输入")):
            return "commands"
    if focus == "timing":
        if ("输入" in question and any(term in question for term in ("往返", "rtt"))
                and any(term in question for term in ("区别", "区分", "分别"))):
            return "wall_clock_split"
    if focus in {"position", "force"}:
        if any(term in question for term in ("当前采样", "当前帧", "当前点", "此刻", "这个采样")):
            return "current_sample"
        samples = re.findall(r"(?:样本|采样点)\s*(\d+)", question)
        if "瞬时" in question and samples == [str(sample)]:
            return "current_sample"
        if (any(term in question for term in ("跟踪", "位移", "rmse"))
                and any(term in question for term in ("内力", "受力"))):
            return "tradeoff"
    return None


def explain(payload, record, catalog=None):
    focus = payload["focus"]
    if focus == "measurements":
        selected = tuple(METHODS) if payload["method"] == "all" else (payload["method"],)
        if any(not any(row.get("sample") == payload["sample"] for row in record["trace"][method])
               for method in selected):
            raise ValueError("当前记录没有选定样本，请刷新记录并重新选择。")
        evidence, choices = _measurement_choices(catalog)
    else:
        evidence, choices = _make_choices(payload, record)
    finding = _requested_finding(focus, payload["instruction"], payload["sample"])
    if finding in choices:
        choices = {finding: choices[finding]}
    return _select(payload, record, evidence, choices)
