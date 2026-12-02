"""Build a source-labeled measurement catalog from the YuMi run records."""

import math
import statistics


METHOD_NAMES = {"ignore": "忽略时延", "pad": "等化时延", "async": "异步补偿"}
GROUP_NAMES = {
    "sampling": "采样与模型设定",
    "commands": "指令与交付输入",
    "tracking": "负载位移与跟踪误差",
    "force": "模型内力",
    "timing": "ROS 消息与实际采样时序",
    "joints": "关节与末端坐标",
    "limitations": "实机与物理指标",
}
AXES = (1, 2, 7, 3, 4, 5, 6)
JOINTS = tuple(
    (field, title, unit)
    for side, label in (("l", "左"), ("r", "右"))
    for field, title, unit in (
        *((f"yumi_joint_{axis}_{side}", f"{label}臂轴 {axis} 位置", "rad") for axis in AXES),
        (f"gripper_{side}_joint", f"{label}夹爪主指位置", "m"),
        (f"gripper_{side}_joint_m", f"{label}夹爪从指位置", "m"),
    )
)


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _display(value):
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, tuple):
        parts = tuple(map(_display, value))
        if all(item is None for item in parts):
            return None
        return " / ".join(item if item is not None else "无记录" for item in parts)
    return str(value) if type(value) is int else format(value, ".7g")


def _values(rows, field):
    values = [_number(row.get(field)) for row in rows]
    return values if values and None not in values else None


def _convert(value, scale):
    return None if value is None else value * scale


def _rms(values):
    return math.sqrt(statistics.fmean(value * value for value in values))


def _p95(values):
    ordered = sorted(values)
    index = 0.95 * (len(ordered) - 1)
    low = math.floor(index)
    high = math.ceil(index)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def _max_difference(left, right):
    if left is None or right is None:
        return None
    return max(abs(a - b) for a, b in zip(left, right))


def _tracking_rows(add, rows, current, times, target, trace_source, method_summary, summary_source):
    position = _values(rows, "p_o_m")
    mm = 1000
    error_source = f"{trace_source} + model.json"
    add("tracking", "全段负载位置最大值", max(position) * mm if position else None, "mm",
        trace_source, "derived")
    if current is not None:
        value = _number(current.get("p_o_m"))
        add("tracking", "当前负载位置", _convert(value, mm), "mm", trace_source, "recorded")
        error = value - target if value is not None and target is not None else None
        add("tracking", "当前带符号误差", _convert(error, mm), "mm", error_source, "derived",
            "负载位置减参考目标。")

    errors = [value - target for value in position] if position and target is not None else None
    reported = _number(method_summary.get("rmse_mm"))
    if errors is None and reported is not None:
        add("tracking", "全段位移 RMSE", reported, "mm", summary_source, "derived",
            "运行摘要已提供此值。当前缺少完整位置序列或参考值，无法从这两项独立复算。")
    else:
        add("tracking", "全段位移 RMSE", _rms(errors) * mm if errors else None, "mm",
            error_source, "derived", "比较窗口包含首末两帧。")
    add("tracking", "全段平均绝对误差", statistics.fmean(map(abs, errors)) * mm if errors else None,
        "mm", error_source, "derived")
    add("tracking", "全段峰值绝对误差", max(map(abs, errors)) * mm if errors else None,
        "mm", error_source, "derived")
    add("tracking", "末帧带符号误差", errors[-1] * mm if errors else None,
        "mm", error_source, "derived", "末帧负载位置减参考目标。")

    step_size = target - position[0] if position and target is not None else 0
    overshoot = None
    band = None
    settling = None
    if errors and step_size:
        direction = math.copysign(1, step_size)
        overshoot = max(0, max(direction * error for error in errors))
        band = abs(step_size) * 0.02
        if times and all(b > a for a, b in zip(times, times[1:])):
            outside = [index for index, error in enumerate(errors) if abs(error) > band]
            first_inside = outside[-1] + 1 if outside else 0
            if first_inside < len(times):
                settling = times[first_inside] - times[0]
            else:
                settling = "窗口内未确认"
    add("tracking", "沿目标方向的最大超调", _convert(overshoot, mm), "mm", error_source,
        "derived", "以首帧到目标确定阶跃方向。")
    add("tracking", "超调百分比", 100 * overshoot / abs(step_size) if overshoot is not None else None,
        "%", error_source, "derived", "最大超调除以阶跃幅值。")
    add("tracking", "2% 调节带半宽", _convert(band, mm), "mm", error_source, "derived",
        "2% 乘以首帧到目标的位移幅值。")
    window = f"检查 {times[0]:g}–{times[-1]:g} s。" if times else "本组缺少完整模型时间。"
    detail = "从首帧起计，判断进入带内后直到末帧均保持。"
    if settling is None:
        detail += "当前来源缺少定义调节带所需的数据。"
    add("tracking", "2% 调节时间", settling, "s", error_source, "derived", window + detail)


def _command_rows(add, rows, current, limit, source):
    fields = {key: _values(rows, key) for key in ("u_L_m", "u_R_m", "v_L_m", "v_R_m")}
    for side, label in (("L", "左"), ("R", "右")):
        u = fields[f"u_{side}_m"]
        v = fields[f"v_{side}_m"]
        add("commands", f"{label}臂发出指令绝对峰值", max(map(abs, u)) * 1000 if u else None,
            "mm", source, "derived")
        add("commands", f"{label}臂实际交付输入绝对峰值", max(map(abs, v)) * 1000 if v else None,
            "mm", source, "derived")
        difference = _max_difference(u, v)
        add("commands", f"{label}臂发出与交付最大绝对差", _convert(difference, 1000), "mm",
            source, "derived", "同采样点比较发出指令与经过队列交付的输入。")
        hits = None
        if u and limit is not None and limit > 0:
            hits = sum(abs(value) >= limit or math.isclose(abs(value), limit, rel_tol=1e-9)
                       for value in u)
        add("commands", f"{label}臂指令到达限幅次数", hits, "次", f"{source} + model.json",
            "derived", "记录的是限幅后值。触及边界无法区分原指令恰好等于限值和发生裁剪。")
        if current is not None:
            sent = _number(current.get(f"u_{side}_m"))
            received = _number(current.get(f"v_{side}_m"))
            add("commands", f"{label}臂当前发出指令", _convert(sent, 1000), "mm", source, "recorded")
            add("commands", f"{label}臂当前交付输入", _convert(received, 1000), "mm", source, "recorded")
    for command, label in (("u", "发出指令"), ("v", "交付输入")):
        delta = _max_difference(fields[f"{command}_L_m"], fields[f"{command}_R_m"])
        add("commands", f"左右{label}最大绝对差", _convert(delta, 1000), "mm", source, "derived")
        if current is not None:
            left = _number(current.get(f"{command}_L_m"))
            right = _number(current.get(f"{command}_R_m"))
            value = None if left is None or right is None else (left - right) * 1000
            add("commands", f"当前左右{label}差", value, "mm", source, "derived", "左臂减右臂。")


def _timing_rows(add, rows, current, method_summary, trace_source, summary_source):
    rtt = [value for row in rows if (value := _number(row.get("round_trip_ms"))) is not None and value >= 0]
    scope = f"逐帧可用记录 {len(rtt)}/{len(rows)}。"
    add("timing", "策略 ROS 往返中位数", statistics.median(rtt) if rtt else None,
        "ms", trace_source, "measured", scope)
    add("timing", "策略 ROS 往返最大值", max(rtt) if rtt else None,
        "ms", trace_source, "measured", scope)
    add("timing", "策略 ROS 往返 P95", _p95(rtt) if rtt else None, "ms",
        trace_source, "measured", scope + "对排序后的样本作线性分位插值。")
    if current is not None:
        value = _number(current.get("round_trip_ms"))
        add("timing", "当前样本 ROS 往返", value if value is not None and value >= 0 else None,
            "ms", trace_source, "measured")
    clocks = _values(rows, "monotonic_time_s")
    intervals = [(b - a) * 1000 for a, b in zip(clocks, clocks[1:])] if clocks else []
    valid = bool(intervals) and all(value > 0 for value in intervals)
    for name, statistic, field in (
        ("实际采样间隔中位数", statistics.median, "sample_interval_median_ms"),
        ("实际采样间隔最大值", max, "sample_interval_max_ms"),
    ):
        add("timing", name, statistic(intervals) if valid else _number(method_summary.get(field)),
            "ms", trace_source if valid else summary_source, "measured",
            "来自相邻样本的单调时钟，区别于名义模型周期。")


def _joint_rows(add, rows, current, limits, trace_source):
    known = [field for field, _, _ in JOINTS if all(_number(row.get(field)) is not None for row in rows)]
    add("joints", "CSV 全段可用关节状态通道", len(known), "路", trace_source, "derived")
    add("joints", "CSV 全段可用臂轴通道", sum(field.startswith("yumi_joint_") for field in known),
        "轴", trace_source, "derived")
    if current is None:
        return
    current_index = rows.index(current)
    before = rows[max(current_index - 1, 0)]
    after = rows[min(current_index + 1, len(rows) - 1)]
    start = _number(before.get("model_time_s"))
    end = _number(after.get("model_time_s"))
    pairs = zip(JOINTS[:9], JOINTS[9:])
    for left, right in pairs:
        fields = (left[0], right[0])
        title = left[1].removeprefix("左").removeprefix("臂")
        unit = left[2]
        values = tuple(_number(current.get(field)) for field in fields)
        notes = []
        for side, field, value in zip(("左", "右"), fields, values):
            model_limits = limits.get(field)
            if isinstance(model_limits, (list, tuple)) and len(model_limits) == 2:
                low, high = map(_number, model_limits)
                if low is not None and high is not None and low <= high:
                    notes.append(f"{side} URDF 范围 [{low:.6g}, {high:.6g}] {unit}。")
                    if value is not None and not low <= value <= high:
                        notes.append(f"{side}当前值超出范围。")
        add("joints", title + "（左 / 右）", values, unit, trace_source, "recorded",
            " ".join(notes))
        speeds = []
        for field in fields:
            first, last = _number(before.get(field)), _number(after.get(field))
            speed = None
            if None not in (first, last, start, end) and end > start:
                speed = (last - first) / (end - start)
            speeds.append(speed)
        add("joints", title + "差分速率（左 / 右）", tuple(speeds), unit + "/s",
            trace_source, "derived", "以模型时间差分估计。端点使用单侧差分。")


def measurement_catalog(record, method, sample=None, *, config=None, limits=None):
    """Return group rows with formatted values, provenance, and explicit missingness."""
    trace = record.get("trace", {})
    if method not in (*METHOD_NAMES, "all"):
        raise ValueError("请选择有效的控制策略。")
    if sample is not None and (type(sample) is not int or sample < 0):
        raise ValueError("请选择有效的记录样本。")
    selected = tuple(METHOD_NAMES) if method == "all" else (method,)
    if any(not trace.get(item) for item in selected):
        raise ValueError("当前记录缺少所选策略的轨迹。")

    config = config or {}
    limits = limits or {}
    target = _number(config.get("step"))
    limit = _number(config.get("commandLimit"))
    period = _number(config.get("Ts"))
    limit = limit if limit is not None and limit > 0 else None
    period = period if period is not None and period > 0 else None
    source = record.get("trace_source") or "记录 CSV"
    summary_source = "本次虚拟机运行摘要" if record.get("source") == "live" else "已有虚拟机运行摘要"
    summary = record.get("summary", {})
    groups = {key: {"id": key, "title": title, "rows": []} for key, title in GROUP_NAMES.items()}
    comparisons = {}
    statuses = {"recorded": "记录", "measured": "记录", "derived": "计算", "missing": "待测"}

    def add(group, label, value, unit, origin, status, note=""):
        value = _display(value)
        if value is None:
            status = "missing"
            note = note or "当前来源没有此项记录或所需数据。"
        groups[group]["rows"].append({
            "parameter": label, "value": value, "unit": unit,
            "source": origin, "status": statuses[status], "note": note,
        })

    if method == "all":
        add("sampling", "策略数值顺序", " ｜ ".join(METHOD_NAMES.values()), "", "页面选择",
            "recorded", "并列项按此顺序展示。关节行中“左 / 右”为同一策略内的通道顺序。")
    add("sampling", "全组记录样本总数", sum(map(len, trace.values())), "条", source, "derived")
    add("sampling", "名义模型采样周期", _convert(period, 1000), "ms", "model.json", "recorded")
    add("sampling", "参考位移", _convert(target, 1000), "mm", "model.json", "recorded")
    add("sampling", "对称指令限幅的绝对值", _convert(limit, 1000), "mm", "model.json", "recorded")
    for key, title, unit in (("loadMass", "模型负载质量", "kg"), ("servoHz", "伺服模型频率", "Hz")):
        if key in config:
            add("sampling", title, _number(config[key]), unit, "model.json", "recorded")
    for key, title, unit in (("spring", "弹簧系数", "N/m"), ("damper", "阻尼系数", "N·s/m")):
        pair = config.get(key)
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            for side, value in zip(("左", "右"), pair):
                add("sampling", f"{side}侧模型{title}", _number(value), unit, "model.json", "recorded")

    for selected_method in selected:
        rows = trace[selected_method]
        current = None
        if sample is not None:
            current = next((row for row in rows if row.get("sample") == sample), None)
            if current is None:
                raise ValueError("当前记录没有选定样本，请刷新记录并重新选择。")
        def method_add(group, label, value, unit, origin, status, note=""):
            if method == "all":
                metric = comparisons.setdefault((group, label, unit), [])
                metric.append((_display(value), origin, status, note))
            else:
                add(group, label, value, unit, origin, status, note)

        times = _values(rows, "model_time_s")
        stats = summary.get("methods", {}).get(selected_method, {})
        method_add("sampling", "样本数", len(rows), "条", source, "derived")
        method_add("sampling", "窗口起始模型时间", times[0] if times else None, "s", source, "recorded")
        method_add("sampling", "窗口结束模型时间", times[-1] if times else None, "s", source, "recorded")
        if current is not None:
            method_add("sampling", "当前样本序号", sample, "步", source, "recorded")
            method_add("sampling", "当前模型时间", _number(current.get("model_time_s")),
                       "s", source, "recorded")
        for side, label in (("L", "左"), ("R", "右")):
            values = _values(rows, f"h_{side}")
            delay = _number(current.get(f"h_{side}")) if current is not None else None
            if delay is None and values and all(value == values[0] for value in values):
                delay = values[0]
            method_add("sampling", f"{label}路注入延迟步数", delay, "步", source, "recorded")
            duration = delay * period * 1000 if delay is not None and period is not None else None
            method_add("sampling", f"{label}路注入延迟换算", duration, "ms", f"{source} + model.json",
                       "derived", "延迟步数乘以模型周期。")

        _command_rows(method_add, rows, current, limit, source)
        _tracking_rows(method_add, rows, current, times, target, source, stats, summary_source)
        force = _values(rows, "F_N")
        peak = max(map(abs, force)) if force else _number(stats.get("peak_force_N"))
        method_add("force", "模型内力绝对峰值", peak, "N", source if force else summary_source,
                   "derived", "取模型输出绝对值的最大值。")
        method_add("force", "模型内力均方根", _rms(force) if force else None, "N", source, "derived")
        if current is not None:
            method_add("force", "当前带符号内力", _number(current.get("F_N")), "N", source, "recorded")
        _timing_rows(method_add, rows, current, stats, source, summary_source)
        _joint_rows(method_add, rows, current, limits, source)

    for (group, label, unit), items in comparisons.items():
        values = [item[0] for item in items]
        available = [item for item in items if item[0] is not None]
        value = " ｜ ".join(item if item is not None else "无记录" for item in values) if available else None
        origin = " / ".join(dict.fromkeys(item[1] for item in (available or items)))
        status = "derived" if any(item[2] == "derived" for item in available) else "recorded"
        notes = [item[3] for item in items]
        if len(set(notes)) == 1:
            note = notes[0]
        else:
            distinct_notes = list(dict.fromkeys(detail for detail in notes if detail))
            note = " ".join(distinct_notes)
        add(group, label, value, unit, origin, status, note)

    for key, name in (
        ("round_trip_median_ms", "原运行全组 ROS 往返中位数"),
        ("round_trip_max_ms", "原运行全组 ROS 往返最大值"),
        ("round_trip_over_20_ms", "原运行全组 ROS 往返超 20 ms 次数"),
    ):
        add("timing", name, _number(summary.get(key)), "次" if key == "round_trip_over_20_ms" else "ms",
            summary_source, "measured", "运行摘要涵盖三种策略。")

    all_rtt = [
        value for rows in trace.values() for row in rows
        if (value := _number(row.get("round_trip_ms"))) is not None and value >= 0
    ]
    add("timing", "原运行全组 ROS 往返 P95", _p95(all_rtt) if all_rtt else None, "ms",
        source, "measured", f"逐帧可用记录 {len(all_rtt)}/{sum(map(len, trace.values()))}。")

    add("joints", "原运行摘要臂轴数量", _number(summary.get("arm_joints")), "轴",
        summary_source, "recorded")
    add("joints", "原运行摘要每样本位置通道", _number(summary.get("joint_states_per_sample")), "路",
        summary_source, "recorded")
    for side, label in (("l", "左"), ("r", "右")):
        coords = summary.get("tips", {}).get(f"gripper_{side}_base")
        for i, axis in enumerate("XYZ"):
            value = _number(coords[i]) if isinstance(coords, (list, tuple)) and len(coords) == 3 else None
            base = summary.get("base") or "记录中的公共基座"
            add("joints", f"原运行末帧 TF · {label}爪基座 {axis}", value, "m", summary_source,
                "recorded", f"相对于 {base} 的平移。该摘要坐标与当前选择的样本无关。")

    for name, unit, note in (
        ("实机 TCP 位移误差", "mm", "需要外部位姿量测。"),
        ("实机接触力与内力", "N", "需要经标定的力传感数据。"),
        ("实机最小碰撞间隙", "mm", "需要碰撞检测或独立几何测量记录。"),
        ("实机碰撞事件", "次", "当前记录没有接触或碰撞监测结果。"),
        ("实机关节转矩", "N·m", "需要机械臂转矩遥测。"),
    ):
        add("limitations", name, None, unit, "无对应实机记录", "missing", note)

    return {"run": record.get("run", ""), "method": method, "groups": list(groups.values())}
