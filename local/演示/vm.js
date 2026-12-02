"use strict";

const node = (id) => document.getElementById(id);
const methods = {
  ignore: { label: "忽略时延", color: "#f0a173" },
  pad: { label: "等化时延", color: "#7dc0fa" },
  async: { label: "异步补偿", color: "#72d8b9" },
};
const views = {
  force: { title: "模型内力", unit: "N", key: "F_N", scale: 1 },
  position: { title: "负载位置", unit: "mm", key: "p_o_m", scale: 1000 },
  timing: { title: "消息往返时延", unit: "ms", key: "round_trip_ms", scale: 1 },
  joints: { title: "首关节角度", unit: "°", key: "yumi_joint_1_l", scale: 180 / Math.PI },
};
const canvas = node("chart");
const context = canvas.getContext("2d");
let data;
let method = "all";
let focus = "force";
let current = 0;
let sampleTimes = [];
let playing = false;
let frame = 0;
let start;
let lastTraceTime = 0;
let reviewRequest = null;
let reviewFocus = null;
let measurementRequest = null;
let measurementData = null;
let measurementExpanded = null;

function format(value, digits = 3) {
  if (!Number.isFinite(value)) return "—";
  if (value && Math.abs(value) < 0.0005) return value.toExponential(2);
  return value.toFixed(digits);
}

function cell(text) {
  const td = document.createElement("td");
  td.textContent = text;
  return td;
}

function fillSummary() {
  const { summary, source } = data;
  const historical = source === "archived";
  node("source").textContent = historical
    ? "已有虚拟机运行统计 · 尚未读到本次虚拟机新采样"
    : "本次虚拟机记录 · " + data.run;
  node("traceSource").textContent = "曲线来源：" + data.trace_source;
  node("summarySource").textContent = historical ? "来源：已有虚拟机运行统计" : "来源：本次虚拟机运行统计";
  node("samples").textContent = summary.samples ?? "—";
  node("arms").textContent = summary.arm_joints ?? "—";
  node("median").textContent = format(summary.round_trip_median_ms) + " ms";
  node("max").textContent = format(summary.round_trip_max_ms) + " ms";
  const overflow = summary.round_trip_over_20_ms;
  node("overflow").textContent = Number.isFinite(overflow) ? "超过 20 ms：" + overflow + " 个样本" : "超过 20 ms：无记录";
  node("base").textContent = "基坐标系：" + (summary.base || "—");
  node("environment").textContent = data.environment || "无环境记录";
  node("tf").replaceChildren();
  for (const [tip, position] of Object.entries(summary.tips || {})) {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    const desc = document.createElement("dd");
    term.textContent = tip;
    desc.textContent = Array.isArray(position) ? position.map((value) => format(value, 4)).join(", ") + " m" : "—";
    row.append(term, desc);
    node("tf").append(row);
  }
  node("summary").replaceChildren();
  for (const [id, info] of Object.entries(methods)) {
    const metrics = summary.methods?.[id] || {};
    const row = document.createElement("tr");
    row.dataset.row = id;
    row.append(cell(info.label), ...[
      metrics.peak_force_N, metrics.rmse_mm, metrics.sample_interval_median_ms,
      metrics.sample_interval_max_ms,
    ].map((value) => cell(format(value))));
    node("summary").append(row);
  }
}

function selectedSeries() {
  const ids = method === "all" ? Object.keys(methods) : [method];
  const view = views[focus];
  const series = [];
  for (const id of ids) {
    const joints = focus === "joints";
    const tracks = joints ? [["左 1", view.key, false], ["右 1", "yumi_joint_1_r", true]] : [["", view.key, false]];
    for (const [suffix, key, dashed] of tracks) {
      const points = (data?.trace?.[id] || []).filter((row) => Number.isFinite(row[key]))
        .map((row) => ({ t: row.model_time_s, y: row[key] * view.scale }));
      if (points.length) series.push({
        label: methods[id].label + (suffix ? " · " + suffix : ""), color: methods[id].color, dashed, points, id,
      });
    }
  }
  return series;
}

function refreshSelectors() {
  document.querySelectorAll("[data-focus]").forEach((item) => item.setAttribute("aria-pressed", item.dataset.focus === focus));
  document.querySelectorAll("[data-method]").forEach((item) => item.setAttribute("aria-pressed", item.dataset.method === method));
  document.querySelectorAll("[data-row]").forEach((item) => { item.dataset.active = item.dataset.row === method; });
}

function updateLegend(series) {
  node("legend").replaceChildren();
  for (const item of series) {
    const label = document.createElement("span");
    const dot = document.createElement("i");
    dot.style.setProperty("--color", item.color);
    if (item.dashed) dot.style.borderRadius = "1px";
    label.append(dot, item.label);
    node("legend").append(label);
  }
}

function nearest(points, target) {
  return points.reduce((best, sample) => Math.abs(sample.t - target) < Math.abs(best.t - target) ? sample : best);
}

function refreshReadout(series) {
  const time = sampleTimes[current];
  node("cursor").value = current;
  node("time").textContent = Number.isFinite(time) ? format(time, 2) + " s" : "—";
  node("readout").replaceChildren();
  if (!Number.isFinite(time)) return;
  for (const item of series) {
    const value = nearest(item.points, time).y;
    const text = document.createElement("span");
    const strong = document.createElement("strong");
    strong.textContent = format(value, 3) + " " + views[focus].unit;
    text.append(item.label + " ", strong);
    node("readout").append(text);
  }
  if (focus === "joints") {
    const id = method === "all" ? "async" : method;
    const rows = data.trace[id];
    const row = rows.reduce((best, sample) =>
      Math.abs(sample.model_time_s - time) < Math.abs(best.model_time_s - time) ? sample : best);
    const line = document.createElement("div");
    line.style.flexBasis = "100%";
    const arrays = ["l", "r"].map((side) => Array.from({ length: 7 }, (_, i) =>
      format(row["yumi_joint_" + (i + 1) + "_" + side] * 180 / Math.PI, 1)).join(", "));
    line.textContent = methods[id].label + " · 关节 1–7（°）· 左 " + arrays[0] + " · 右 " + arrays[1];
    node("readout").append(line);
  }
}

function chart(series) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = Math.min(devicePixelRatio || 1, 3);
  const pixelWidth = Math.round(width * scale);
  const pixelHeight = Math.round(height * scale);
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, height);
  const title = views[focus];
  canvas.setAttribute("aria-label", title.title + "随模型时间变化的曲线");
  const note = node("chartNotice");
  note.hidden = series.length !== 0;
  note.textContent = data && focus === "timing" && data.source === "archived"
    ? "主机复算 CSV 未记录逐样本 RTT。页面上方显示已有虚拟机的 RTT 统计。"
    : data ? "当前选择无逐样本曲线。" : "加载采样记录…";
  if (!series.length) return;

  const box = { x: 57, y: 30, w: Math.max(width - 79, 30), h: height - 69 };
  const all = series.flatMap((item) => item.points);
  const last = Math.max(...all.map((point) => point.t), 0.01);
  const values = all.map((point) => point.y);
  const lower = Math.min(0, ...values);
  const upper = Math.max(...values, title.key === "F_N" ? 0.01 : lower + .01);
  const minimum = lower < 0 ? lower * 1.08 : 0;
  const maximum = upper * 1.08;
  const px = (time) => box.x + (time / last) * box.w;
  const py = (value) => box.y + box.h * (1 - (value - minimum) / (maximum - minimum));
  const stroke = (points, color, lineWidth = 1) => {
    context.beginPath();
    context.moveTo(...points[0]);
    for (const point of points.slice(1)) context.lineTo(...point);
    context.strokeStyle = color;
    context.lineWidth = lineWidth;
    context.stroke();
  };
  context.font = '11px "Segoe UI","Microsoft YaHei UI",sans-serif';
  context.fillStyle = "#d6e1ef";
  context.fillText(title.title + " · " + title.unit, 14, 18);
  context.font = "10px Consolas,monospace";
  context.fillStyle = "#b4c7dd";
  context.textAlign = "right";
  for (let row = 0; row < 5; row += 1) {
    const y = box.y + row * box.h / 4;
    stroke([[box.x, y], [box.x + box.w, y]], "#3b4c63");
    context.fillText(format(maximum - row / 4 * (maximum - minimum), 2), box.x - 6, y + 3);
  }
  context.textAlign = "center";
  for (let column = 0; column < 7; column += 1) {
    const x = box.x + column * box.w / 6;
    stroke([[x, box.y], [x, box.y + box.h]], "#35465d");
    context.fillText(format(last * column / 6, 2), x, box.y + box.h + 14);
  }
  context.font = '10px "Segoe UI","Microsoft YaHei UI",sans-serif';
  context.fillText("模型时间 / s", box.x + box.w / 2, height - 8);
  context.textAlign = "left";
  for (const item of series) {
    context.setLineDash(item.dashed ? [5, 3] : []);
    stroke(item.points.map((point) => [px(point.t), py(point.y)]), item.color, 2.1);
  }
  context.setLineDash([3, 3]);
  const time = sampleTimes[current];
  const x = px(time);
  stroke([[x, box.y], [x, box.y + box.h]], "#e6effa");
  context.setLineDash([]);
  for (const item of series) {
    const selected = nearest(item.points, time);
    context.beginPath();
    context.arc(px(selected.t), py(selected.y), 3.6, 0, Math.PI * 2);
    context.fillStyle = item.color;
    context.fill();
  }
}

function render() {
  const series = selectedSeries();
  chart(series);
  refreshReadout(series);
  if (Number.isFinite(sampleTimes[current])) lastTraceTime = sampleTimes[current];
  syncReviewScope();
}

function pause() {
  cancelAnimationFrame(frame);
  playing = false;
  node("play").textContent = "播放";
  syncReviewScope();
}

function setView(nextMethod, nextFocus, anchored = false) {
  const methodChanged = nextMethod !== method;
  if (methodChanged || nextFocus !== focus) resetReview("视图已切换，可重新发起复核。");
  pause();
  const time = sampleTimes[current] || 0;
  method = nextMethod;
  focus = nextFocus;
  const series = selectedSeries();
  sampleTimes = [...new Set(series.flatMap((item) => item.points.map((point) => point.t)))].sort((a, b) => a - b);
  current = anchored && sampleTimes.length ? sampleTimes.reduce((best, sample, index) =>
    Math.abs(sample - time) < Math.abs(sampleTimes[best] - time) ? index : best, 0) : 0;
  node("cursor").max = Math.max(0, sampleTimes.length - 1);
  node("cursor").disabled = sampleTimes.length < 2;
  node("play").disabled = sampleTimes.length < 2;
  updateLegend(series);
  refreshSelectors();
  render();
  if (methodChanged && node("measurementPanel").open) loadMeasurements();
}

function animation(now) {
  const target = (now - start) / 1000;
  while (current < sampleTimes.length - 1 && sampleTimes[current + 1] <= target) current += 1;
  render();
  if (current >= sampleTimes.length - 1) pause();
  else frame = requestAnimationFrame(animation);
}

async function load() {
  node("reload").disabled = true;
  node("error").hidden = true;
  resetReview("正在刷新记录。");
  stopMeasurements();
  if (node("measurementPanel").open) measurementStatus("正在刷新记录…");
  syncReviewScope();
  try {
    const response = await fetch("/api/vm-results", { cache: "no-store" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "记录读取失败。");
    data = result;
    fillSummary();
    setView(method, focus, true);
  } catch (error) {
    node("error").hidden = false;
    node("error").textContent = error.message;
    if (!data) node("source").textContent = "YuMi 记录暂时不可用";
  } finally {
    node("reload").disabled = false;
    if (node("reviewStatus").textContent === "正在刷新记录。") {
      reviewStatus("已更新记录状态，可重新发起复核。");
    }
    syncReviewScope();
    if (node("measurementPanel").open) loadMeasurements();
  }
}

async function diagnose(event) {
  event.preventDefault();
  const question = node("question").value.trim();
  if (!question) return;
  const ask = node("ask");
  if (ask.disabled) return;
  ask.disabled = true;
  node("answer").textContent = "本地大模型正在选择诊断视图…";
  try {
    const response = await fetch("/api/vm-diagnose", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction: question }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "诊断请求失败。");
    if (!Object.hasOwn(views, result.focus) || (result.method !== "all" && !Object.hasOwn(methods, result.method))) {
      throw new Error("模型视图超出允许范围。");
    }
    setView(result.method, result.focus, true);
    const route = result.route === "calibrated" ? " · 监督适配层" : "";
    node("answer").textContent = result.detail + " " + result.mode + route
      + (Number.isFinite(result.inference_ms) ? " · " + result.inference_ms + " ms" : "");
  } catch (error) {
    node("answer").textContent = error.message;
  } finally {
    ask.disabled = false;
  }
}

function reviewSnapshot() {
  const rows = data?.trace?.[method === "all" ? "async" : method];
  const valid = rows?.filter((row) => Number.isInteger(row.sample)) || [];
  if (!valid.length) return null;
  const row = valid.reduce((best, item) =>
    Math.abs(item.model_time_s - lastTraceTime) < Math.abs(best.model_time_s - lastTraceTime) ? item : best);
  return { method, focus, sample: row.sample, time: row.model_time_s, run: data.run };
}

function syncReviewScope() {
  const snapshot = reviewSnapshot();
  const submit = node("reviewSubmit");
  submit.disabled = !snapshot || playing || reviewRequest !== null || node("reload").disabled;
  node("measureReview").disabled = submit.disabled || measurementData?.method !== method
    || measurementData?.run !== snapshot?.run;
  const scope = snapshot
    ? [method === "all" ? "全部策略" : methods[method].label,
      reviewFocus === "measurements" ? "测量参数" : views[focus].title,
      "样本 " + snapshot.sample + "（" + format(snapshot.time, 2) + " s）"].join(" · ")
    : "等待采样记录";
  if (node("reviewScope").textContent !== scope) node("reviewScope").textContent = scope;
}

function reviewStatus(message, tone = "") {
  node("reviewStatus").textContent = message;
  node("reviewStatus").dataset.tone = tone;
}

function resetReview(message) {
  if (!reviewRequest && node("reviewResult").hidden && node("reviewStatus").dataset.tone !== "error") return;
  if (reviewRequest) reviewRequest.abort();
  reviewRequest = null;
  reviewFocus = null;
  node("reviewResult").hidden = true;
  node("reviewSubmit").textContent = "复核当前视图";
  reviewStatus(message);
}

function renderReview(result) {
  if (typeof result.conclusion !== "string" || typeof result.model !== "string" || typeof result.run !== "string") {
    throw new Error("复核服务未返回有效结论。");
  }
  const elapsed = Number.isFinite(result.inference_ms) ? " · " + result.inference_ms + " ms" : "";
  node("reviewMeta").textContent = [result.model + elapsed, result.run].join(" · ");
  node("reviewConclusion").textContent = result.conclusion;
  const evidence = node("reviewEvidence");
  evidence.replaceChildren();
  for (const item of Array.isArray(result.evidence) ? result.evidence : []) {
    if (typeof item?.label !== "string" || typeof item.source !== "string") continue;
    const row = document.createElement("div");
    const label = document.createElement("dt");
    const value = document.createElement("dd");
    const source = document.createElement("small");
    label.textContent = item.label;
    value.textContent = item.value ?? "—";
    source.textContent = item.source;
    value.append(source);
    row.append(label, value);
    evidence.append(row);
  }
  node("reviewEvidenceSection").hidden = !evidence.childElementCount;
  const checks = node("reviewChecks");
  checks.replaceChildren();
  for (const item of Array.isArray(result.checks) ? result.checks : []) {
    if (typeof item !== "string") continue;
    const step = document.createElement("li");
    step.textContent = item;
    checks.append(step);
  }
  node("reviewChecksSection").hidden = !checks.childElementCount;
  node("reviewLimitation").textContent = typeof result.limitation === "string" ? result.limitation : "";
  node("reviewLimitation").hidden = !node("reviewLimitation").textContent;
  node("reviewResult").hidden = false;
}

async function explain(selectedFocus) {
  const snapshot = reviewSnapshot();
  if (!snapshot || playing || reviewRequest || node("reload").disabled) return;
  const { method, sample, run } = snapshot;
  const focus = selectedFocus || snapshot.focus;
  const measuring = focus === "measurements";
  const defaultQuestion = measuring ? "目前有哪些量可以验证，哪些还需补测？" : "请根据当前记录复核此视图。";
  const instruction = node("reviewQuestion").value.trim() || defaultQuestion;
  const request = new AbortController();
  reviewRequest = request;
  reviewFocus = focus;
  node("reviewResult").hidden = true;
  node("reviewSubmit").textContent = "复核中…";
  reviewStatus(measuring ? "正在复核当前策略的测量清单。" : "正在读取当前视图的证据并复核。");
  syncReviewScope();
  if (measuring) {
    node("reviewStatus").focus({ preventScroll: true });
    node("reviewStatus").scrollIntoView({ block: "nearest" });
  }
  try {
    const response = await fetch("/api/vm-explain", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction, method, focus, sample }),
      signal: request.signal,
    });
    const result = await response.json();
    if (request !== reviewRequest) return;
    if (!response.ok) throw new Error(result.error || "复核请求失败，请重试。");
    if (result.run !== run) throw new Error("复核记录与当前页面不同，请刷新记录后重试。");
    renderReview(result);
    reviewStatus("复核完成。");
  } catch (error) {
    if (request !== reviewRequest) return;
    reviewStatus(error instanceof SyntaxError ? "复核服务返回异常，请稍后重试。" : error.message, "error");
  } finally {
    if (request === reviewRequest) {
      reviewRequest = null;
      node("reviewSubmit").textContent = "复核当前视图";
      syncReviewScope();
    }
  }
}

function measurementStatus(message, tone = "") {
  node("measurementStatus").textContent = message;
  node("measurementStatus").dataset.tone = tone;
}

function stopMeasurements() {
  if (measurementRequest) measurementRequest.abort();
  measurementRequest = null;
  measurementData = null;
  const groups = node("measurementGroups");
  if (groups.childElementCount) {
    measurementExpanded = new Set(Array.from(groups.querySelectorAll("details[open]"),
      (group) => group.dataset.title));
    groups.replaceChildren();
  }
}

function renderMeasurements(result) {
  const states = { recorded: "记录", measured: "测量", derived: "计算", missing: "待测" };
  let total = 0;
  let missing = 0;
  for (const group of result.groups) {
    if (typeof group?.title !== "string" || !Array.isArray(group.rows)) continue;
    const category = document.createElement("details");
    category.className = "measurement-group";
    category.dataset.title = group.title;
    category.open = measurementExpanded?.has(group.title) || false;
    const heading = document.createElement("summary");
    const count = document.createElement("small");
    count.textContent = group.rows.length + " 项";
    heading.append(group.title, count);
    const items = document.createElement("ul");
    for (const row of group.rows) {
      if (typeof row?.parameter !== "string") continue;
      const item = document.createElement("li");
      const parameter = document.createElement("span");
      parameter.className = "measurement-parameter";
      parameter.textContent = row.parameter;
      const badge = document.createElement("span");
      badge.className = "measurement-badge";
      const state = states[row.status] || row.status || "未分类";
      badge.dataset.status = state;
      badge.textContent = state;
      if (state === "待测") missing += 1;
      const value = document.createElement("strong");
      value.className = "measurement-value";
      value.textContent = [row.value == null || row.value === "" ? "—" : row.value, row.unit]
        .filter((part) => part != null && part !== "").join(" ");
      const origin = document.createElement("small");
      origin.className = "measurement-origin";
      origin.textContent = row.source || "无来源记录";
      item.append(parameter, badge, value, origin);
      if (row.note) {
        const note = document.createElement("p");
        note.className = "measurement-note";
        note.textContent = row.note;
        item.append(note);
      }
      items.append(item);
      total += 1;
    }
    category.append(heading, items);
    node("measurementGroups").append(category);
  }
  const strategy = method === "all" ? "全部策略" : methods[method].label;
  measurementStatus(total ? strategy + " · " + total + " 项 · 待测 " + missing + " 项"
    : "当前记录没有可用的参数清单。");
  return total;
}

async function loadMeasurements() {
  if (!node("measurementPanel").open) return;
  stopMeasurements();
  syncReviewScope();
  if (!data || node("reload").disabled) {
    measurementStatus("等待采样记录…");
    return;
  }
  const run = data.run;
  const selectedMethod = method;
  const request = new AbortController();
  measurementRequest = request;
  measurementStatus("正在读取参数清单…");
  try {
    const response = await fetch("/api/vm-measurements?" + new URLSearchParams({ method: selectedMethod }), {
      cache: "no-store", signal: request.signal,
    });
    const result = await response.json();
    if (measurementRequest !== request) return;
    if (!response.ok) throw new Error(result.error || "参数清单读取失败。");
    if (result.run !== run || result.method !== selectedMethod || !Array.isArray(result.groups)) {
      throw new Error("清单与当前记录或策略不同，请刷新记录后重试。");
    }
    if (renderMeasurements(result)) measurementData = result;
  } catch (error) {
    if (measurementRequest !== request) return;
    const message = error instanceof SyntaxError ? "暂时读不到参数清单，请刷新后重试。" : error.message;
    measurementStatus(message, "error");
  } finally {
    if (measurementRequest === request) measurementRequest = null;
    syncReviewScope();
  }
}

node("reload").addEventListener("click", load);
node("diagnose").addEventListener("submit", diagnose);
node("reviewForm").addEventListener("submit", (event) => {
  event.preventDefault();
  explain();
});
node("measureReview").addEventListener("click", () => explain("measurements"));
node("measurementPanel").addEventListener("toggle", () => {
  if (node("measurementPanel").open) loadMeasurements();
  else {
    stopMeasurements();
    syncReviewScope();
  }
});
node("reviewQuestion").addEventListener("input", () => {
  resetReview("补充问题已更新，可重新发起复核。");
  syncReviewScope();
});
node("cursor").addEventListener("input", (event) => {
  resetReview("采样时间已切换，可重新发起复核。");
  pause();
  current = Number(event.target.value);
  render();
});
node("play").addEventListener("click", () => {
  if (playing) { pause(); return; }
  resetReview("回放已开始。暂停后可复核当前样本。");
  if (current >= sampleTimes.length - 1) current = 0;
  playing = true;
  node("play").textContent = "暂停";
  syncReviewScope();
  start = performance.now() - 1000 * sampleTimes[current];
  frame = requestAnimationFrame(animation);
});
document.querySelectorAll("[data-focus]").forEach((button) => {
  button.addEventListener("click", () => setView(method, button.dataset.focus, true));
});
document.querySelectorAll("[data-method]").forEach((button) => {
  button.addEventListener("click", () => setView(button.dataset.method, focus, true));
});
document.querySelectorAll("[data-question]").forEach((button) => {
  button.addEventListener("click", () => { node("question").value = button.dataset.question; });
});

const navigationLinks = Array.from(document.querySelectorAll(".top nav a"));
function updateNavigation() {
  const active = navigationLinks.find((link) => link.hash === location.hash) || navigationLinks[0];
  navigationLinks.forEach((link) => {
    if (link === active) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  });
}

document.querySelectorAll(".simulation iframe").forEach((frame) => {
  const sizeObserver = new ResizeObserver(([entry]) => {
    frame.style.height = `${Math.ceil(entry.target.getBoundingClientRect().height)}px`;
  });
  function observeContent() {
    sizeObserver.disconnect();
    const content = frame.contentDocument?.querySelector("main");
    if (content) sizeObserver.observe(content);
  }
  frame.addEventListener("load", observeContent);
  observeContent();
});

window.addEventListener("hashchange", updateNavigation);
updateNavigation();
new ResizeObserver(render).observe(canvas);
load();
