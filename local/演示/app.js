"use strict";

const canvas = document.querySelector("#workcell");
const context = canvas.getContext("2d");
const ui = Object.fromEntries([
  "runState", "taskForm", "instruction", "backend", "start", "reset", "scenarioNote",
  "planResult", "planTarget", "planMode", "planDetail", "armA", "armB", "fixtureState",
  "playPause", "seek", "clock", "speed", "eventCount", "eventList",
].map((id) => [id, document.getElementById(id)]));
const cases = {
  normal: {
    order: ["red", "blue", "green"],
    note: "A 退出共享区后，B 获得访问权并完成装配。",
  },
  occlusion: {
    order: ["green", "red", "blue"],
    note: "交接后注入短时遮挡。B 等待新一帧观测复核后再取件。",
  },
  timeout: {
    order: ["blue", "green", "red"],
    note: "A 放件后模拟通信超时。共享区保留占用，B 不进入。",
  },
};
const objects = {
  red: { color: "#fa766a", shade: "#bd4b47", label: "红", shape: "圆形", english: "RED / CIRCLE" },
  blue: { color: "#65acf5", shade: "#387ac0", label: "蓝", shape: "方形", english: "BLUE / SQUARE" },
  green: { color: "#73dcae", shade: "#389876", label: "绿", shape: "三角形", english: "GREEN / TRIANGLE" },
};
const rackPositions = [[117, 206], [214, 206], [311, 206]];
const slotPositions = [[691, 206], [786, 206], [881, 206]];
const fixture = [500, 267];
const parkA = [343, 396];
const parkB = [657, 396];
const approaches = { A: [405, 282], B: [595, 282] };
const sharedLimits = { left: 440, right: 560, top: 130, bottom: 335 };
const bases = {
  A: { p: [205, 397], side: -1, line: "#55c5da", dark: "#1b6473", light: "#a7e6ed" },
  B: { p: [795, 397], side: 1, line: "#edb45f", dark: "#79582b", light: "#ffe0a4" },
};
const font = '"Segoe UI","Microsoft YaHei UI","Microsoft YaHei",sans-serif';
const mono = 'Consolas,monospace';

let scenario = "normal";
let timeline = [];
let eventButtons = [];
let duration = 0;
let time = 0;
let playing = false;
let raf = 0;
let request = null;
let lastFrame = null;
let lastEvent = -1;

function initialState() {
  return {
    A: parkA, B: parkB, workpiece: null, location: "rack", slot: null,
    lock: null, frozen: false, fixtureSeen: false,
    armA: "待命", armB: "待命", fixtureText: "空闲 · 未授权",
    status: "待运行", tone: "", obscured: false,
  };
}

function crossesSharedZone(from, to) {
  return Math.max(from[0], to[0]) >= sharedLimits.left
    && Math.min(from[0], to[0]) <= sharedLimits.right
    && Math.max(from[1], to[1]) >= sharedLimits.top
    && Math.min(from[1], to[1]) <= sharedLimits.bottom;
}

function validateTransition(before, after) {
  for (const id of ["A", "B"]) {
    const moved = before[id][0] !== after[id][0] || before[id][1] !== after[id][1];
    if (moved && (before.frozen || (crossesSharedZone(before[id], after[id]) && before.lock !== id))) {
      throw new Error("共享区联锁拒绝移动 " + id + "。");
    }
  }
  if (before.lock !== after.lock) {
    if (before.frozen || (before.lock && (after.lock || crossesSharedZone(before[before.lock], before[before.lock])))) {
      throw new Error("共享区仍有占用，无法更换授权。");
    }
    if (after.lock === "B" && (!before.fixtureSeen || before.obscured || before.location !== "fixture")) {
      throw new Error("B 进入前需要有效的工件复核。");
    }
  }
  if (before.location !== after.location && (before.location === "fixture" || after.location === "fixture")) {
    const actor = after.location === "fixture" ? before.location : after.location;
    if (before.lock !== actor || before[actor]?.[0] !== fixture[0] || before[actor]?.[1] !== fixture[1]) {
      throw new Error("工件交接需要有效的共享区授权和夹具位置。");
    }
  }
}

function makeTimeline(plan, selectedCase) {
  const events = [];
  const [rackX, rackY] = rackPositions[cases[selectedCase].order.indexOf(plan.target_color)];
  const [slotX, slotY] = slotPositions[plan.slot - 1];
  const position = [rackX, rackY - 9];
  const slot = [slotX, slotY - 10];
  let state = initialState();
  let end = 0;
  function add(ms, agent, label, changes, tone = "") {
    end += ms;
    const nextState = { ...state, ...changes };
    validateTransition(state, nextState);
    state = nextState;
    events.push({ time: end, agent, label, tone, state });
  }
  add(0, "协调器", "接收装配目标，派发取料与装配子任务", {
    workpiece: plan.target_color, slot: plan.slot, status: "执行中", armA: "识别工件", armB: "等待交接",
  });
  add(420, "机械臂 A", "复核料盘中的目标工件", { armA: "移向料盘" });
  add(830, "机械臂 A", "到达取料位置", { A: position });
  add(230, "机械臂 A", "夹爪闭合并确认持有工件", { location: "A", armA: "运往共享区外" });
  add(760, "机械臂 A", "停在共享区外，申请夹具访问权", { A: approaches.A });
  add(310, "协调器", "共享区空闲，授权 A 进入", { lock: "A", fixtureText: "空闲 · 授权 A", armA: "进入共享区" });
  add(670, "机械臂 A", "将工件移动到交接夹具上方", { A: fixture, armA: "放置工件" });
  add(260, "夹具", "检测到工件放置，等待 A 退出", {
    location: "fixture", fixtureText: "工件在位 · A 占用", armA: "待退出共享区",
  });
  if (selectedCase === "timeout") {
    add(550, "协调器", "注入 A 通信中断，未收到退出确认", {
      status: "等待通信复核", tone: "warn", armA: "通信中断", armB: "继续等待",
    }, "warn");
    add(900, "联锁", "等待超时，冻结交接授权并保持共享区占用", {
      status: "已联锁停止", tone: "stop", frozen: true,
      armA: "停止 · 待人工复核", armB: "禁止进入", fixtureText: "工件在位 · 冻结占用",
    }, "stop");
    return events;
  }
  add(700, "机械臂 A", "退出共享区，报告已到区外", { A: approaches.A, armA: "区外待命" });
  add(260, "协调器", "复核 A 已退出，释放共享区占用", {
    lock: null, fixtureText: "工件在位 · 待复核", armA: "返回待命位",
  });
  add(620, "机械臂 A", "返回待命位", { A: parkA, armA: "已完成取料" });
  if (selectedCase === "occlusion") {
    add(200, "上方相机", "注入视觉遮挡，当前帧无法确认夹具状态", {
      obscured: true, status: "等待视觉复核", tone: "warn",
      fixtureText: "视觉不可确认 · 未授权", armB: "等待新帧",
    }, "warn");
    add(1100, "联锁", "保持未授权状态，B 留在区外", {
      status: "等待视觉复核",
    }, "warn");
    add(700, "上方相机", "遮挡消失，新观测确认夹具中有工件", {
      obscured: false, fixtureSeen: true, status: "执行中", tone: "", fixtureText: "工件在位 · 复核通过",
    });
  } else {
    add(390, "上方相机", "新观测确认夹具中有工件", {
      fixtureSeen: true, fixtureText: "工件在位 · 复核通过",
    });
  }
  add(650, "机械臂 B", "在共享区外申请夹具访问权", { B: approaches.B, armB: "区外等待授权" });
  add(300, "协调器", "确认 A 已退出且工件可见，授权 B 进入", {
    lock: "B", fixtureText: "工件在位 · 授权 B", armB: "进入共享区",
  });
  add(650, "机械臂 B", "到达夹具取件位置", { B: fixture });
  add(240, "机械臂 B", "闭合夹爪，夹具反馈工件已取走", {
    location: "B", fixtureSeen: false, fixtureText: "工件已取 · B 占用", armB: "运往装配区",
  });
  add(660, "机械臂 B", "退出共享区", { B: approaches.B });
  add(240, "协调器", "复核 B 已退出，释放共享区占用", { lock: null, fixtureText: "空闲 · 未授权" });
  add(760, "机械臂 B", "到达 " + plan.slot + " 号槽上方", { B: slot, armB: "放入目标槽位" });
  add(300, "装配区", "确认工件已入 " + plan.slot + " 号槽", { location: "slot", armB: "返回待命位" });
  add(650, "协调器", "装配结束，两臂均处于区外", { B: parkB, status: "已完成", armB: "已完成装配" });
  return events;
}

function stateAt(currentTime) {
  if (!timeline.length) return { state: initialState(), index: -1 };
  let index = 0;
  while (index + 1 < timeline.length && timeline[index + 1].time <= currentTime) index += 1;
  const previous = timeline[index];
  if (index + 1 === timeline.length) return { state: previous.state, index };
  const next = timeline[index + 1];
  const span = (currentTime - previous.time) / (next.time - previous.time);
  const mix = span * span * (3 - 2 * span);
  const blend = (from, to) => from.map((axis, i) => axis + (to[i] - axis) * mix);
  return {
    index,
    state: { ...previous.state,
      A: blend(previous.state.A, next.state.A), B: blend(previous.state.B, next.state.B) },
  };
}

function rect(x, y, width, height, radius, fill, stroke) {
  context.beginPath();
  context.roundRect(x, y, width, height, radius);
  if (fill) { context.fillStyle = fill; context.fill(); }
  if (stroke) { context.strokeStyle = stroke; context.stroke(); }
}

function circle(x, y, radius, fill, stroke) {
  context.beginPath();
  context.arc(x, y, radius, 0, Math.PI * 2);
  if (fill) { context.fillStyle = fill; context.fill(); }
  if (stroke) { context.strokeStyle = stroke; context.stroke(); }
}

function line(points, width, color) {
  context.beginPath();
  context.moveTo(...points[0]);
  for (const point of points.slice(1)) context.lineTo(...point);
  context.lineCap = "round";
  context.lineJoin = "round";
  context.lineWidth = width;
  context.strokeStyle = color;
  context.stroke();
  context.lineWidth = 1;
}

function text(value, x, y, color, size = 13, align = "left", weight = 500, face = font) {
  context.font = weight + " " + size + "px " + face;
  context.fillStyle = color;
  context.textAlign = align;
  context.textBaseline = "middle";
  context.fillText(value, x, y);
}

function drawPart(color, x, y, selected) {
  const info = objects[color];
  if (selected) circle(x, y, 29, "#e9fff124", "#d6f5ea");
  context.save();
  context.translate(x, y);
  context.shadowColor = "#0009";
  context.shadowBlur = 8;
  context.shadowOffsetY = 4;
  context.beginPath();
  if (color === "red") {
    context.arc(0, 0, 19, 0, Math.PI * 2);
  } else if (color === "blue") {
    context.roundRect(-17, -17, 34, 34, 4);
  } else {
    context.moveTo(0, -22);
    context.lineTo(21, 16);
    context.lineTo(-21, 16);
    context.closePath();
  }
  const fill = context.createLinearGradient(0, -19, 0, 18);
  fill.addColorStop(0, info.color);
  fill.addColorStop(1, info.shade);
  context.fillStyle = fill;
  context.fill();
  context.shadowColor = "transparent";
  context.lineWidth = 1.5;
  context.strokeStyle = info.color;
  context.stroke();
  context.restore();
}

function drawArm(id, hand, carrying) {
  const arm = bases[id];
  const [bx, by] = arm.p;
  const [hx, hy] = hand;
  const dx = hx - bx;
  const dy = hy - by;
  const length = Math.hypot(dx, dy);
  const link = 169;
  const angle = Math.atan2(dy, dx);
  const bend = Math.acos(Math.min(length / (2 * link), 1)) * arm.side;
  const elbow = [bx + link * Math.cos(angle + bend), by + link * Math.sin(angle + bend)];

  circle(bx, by, 41, "#14252d", arm.dark);
  circle(bx, by, 34, "#1b3039", "#4a656b");
  circle(bx, by, 27, "#102129", arm.dark);
  for (let i = 0; i < 4; i += 1) {
    const a = Math.PI / 4 + i * Math.PI / 2;
    circle(bx + 34 * Math.cos(a), by + 34 * Math.sin(a), 2.5, "#769095");
  }

  line([arm.p, elbow, hand], 29, "#09141bc2");
  line([arm.p, elbow, hand], 24, arm.dark);
  line([arm.p, elbow, hand], 17, arm.line);
  const inner = [elbow[0] + (hx - elbow[0]) * .85, elbow[1] + (hy - elbow[1]) * .85];
  line([arm.p, elbow, inner], 5, arm.light);
  circle(bx, by, 20, arm.dark, arm.light);
  circle(...elbow, 15, arm.dark, arm.light);
  circle(...elbow, 7, arm.line, "#0c232b");
  text(id, bx, by, "#f0f9f8", 21, "center", 700, mono);

  context.save();
  context.translate(hx, hy);
  context.rotate(Math.atan2(hy - elbow[1], hx - elbow[0]));
  rect(-11, -12, 16, 24, 4, arm.dark, arm.light);
  const jaw = carrying ? 19 : 24;
  for (const side of [-1, 1]) {
    line([[0, side * 10], [7, side * jaw], [16, side * jaw]], 4, arm.light);
  }
  context.restore();
}

function drawScene(state, cameraOnly = false) {
  const gradient = context.createLinearGradient(0, 0, 0, 510);
  gradient.addColorStop(0, "#14232b");
  gradient.addColorStop(1, "#0c181f");
  context.fillStyle = gradient;
  context.fillRect(0, 0, 1000, 510);
  for (let x = 19; x < 1000; x += 21) {
    for (let y = 17; y < 510; y += 21) circle(x, y, 0.8, "#79949b30");
  }
  text("上方相机  /  TOP VIEW", 30, 29, "#adc6c9", 14, "left", 650);
  text("共享工位  /  WORKCELL", 970, 29, "#adc6c9", 14, "right", 650);
  rect(31, 54, 938, 413, 14, "#15283182", "#36515d");
  rect(65, 84, 298, 198, 11, "#182e36", "#3e5863");
  rect(642, 84, 291, 198, 11, "#182e36", "#3e5863");
  text("料盘  /  PARTS TRAY", 85, 111, "#dbebeb", 16, "left", 700);
  text("装配区  /  ASSEMBLY SLOTS", 658, 111, "#dbebeb", 16, "left", 700);
  line([[85, 133], [342, 133]], 1, "#3a555d");
  line([[658, 133], [917, 133]], 1, "#3a555d");

  const locked = state.lock !== null;
  const warning = state.tone === "stop";
  const boundary = warning ? "#ec8b7e" : locked ? "#d9ad64" : "#67b9a2";
  context.setLineDash([6, 6]);
  rect(sharedLimits.left, sharedLimits.top, sharedLimits.right - sharedLimits.left,
    sharedLimits.bottom - sharedLimits.top, 10, locked ? "#a57b452c" : "#32816d21", boundary);
  context.setLineDash([]);
  text("共享区", 500, 154, "#dfefee", 17, "center", 700);
  text("SHARED ZONE", 500, 177, boundary, 13, "center", 700, mono);
  text(locked ? (warning ? "占用冻结" : "授权 " + state.lock) : "未授权", 500, 306, boundary, 13, "center", 700);
  rect(458, 237, 84, 60, 8, "#284651", "#85a8a5");
  rect(468, 246, 64, 42, 6, "#13252d", "#486e75");
  circle(470, 249, 2, "#8aa6a6");
  circle(530, 285, 2, "#8aa6a6");
  if (state.location !== "fixture" && !state.obscured) text("交接夹具", 500, 267, "#b4c8c9", 13, "center");

  cases[scenario].order.forEach((color, index) => {
    const [x, y] = rackPositions[index];
    const active = color === state.workpiece;
    const here = !active || state.location === "rack";
    rect(x - 40, y - 48, 80, 95, 8, "#10252e", active ? "#8bc9b6" : "#3a5863");
    if (here) drawPart(color, x, y - 9, active);
    const caption = objects[color];
    text(caption.label + "色" + caption.shape, x, y + 23, "#dbe9eb", 14, "center", 650);
    text(caption.english, x, y + 39, "#abc2c4", 10, "center", 650, mono);
  });
  slotPositions.forEach(([x, y], index) => {
    const slot = index + 1;
    const active = slot === state.slot;
    rect(x - 40, y - 48, 80, 95, 8, "#10252e", active ? "#8bc9b6" : "#3a5863");
    circle(x, y - 10, 23, active ? "#1a3b37" : "#1a333b", active ? "#8bc9b6" : "#4c6e76");
    text(String(slot), x, y - 10, "#dbe9eb", 26, "center", 700, mono);
    text(slot + " 号槽", x, y + 29, "#dbe9eb", 13, "center", 650);
  });

  if (!cameraOnly) {
    drawArm("A", state.A, state.location === "A");
    drawArm("B", state.B, state.location === "B");
    text("机械臂 A  ·  取料", bases.A.p[0], 453, "#a7e6ed", 16, "center", 700);
    text("机械臂 B  ·  装配", bases.B.p[0], 453, "#ffe0a4", 16, "center", 700);
  }
  if (state.workpiece && state.location !== "rack") {
    const holder = state.location === "fixture" ? fixture
      : state.location === "slot" ? slotPositions[state.slot - 1] : state[state.location];
    const verticalShift = state.location === "slot" ? -10 : 0;
    drawPart(state.workpiece, holder[0], holder[1] + verticalShift, false);
  }
  if (state.obscured) {
    context.save();
    context.globalAlpha = .93;
    rect(444, 222, 112, 80, 6, "#815b34", "#e7b56f");
    for (let x = 455; x <= 532; x += 13) line([[x, 228], [x + 12, 250]], 2, "#f3c78536");
    text("视觉遮挡", 500, 265, "#fff0d0", 16, "center", 700);
    context.restore();
  }

}

function render() {
  const { state, index } = stateAt(time);
  drawScene(state);
  ui.seek.value = duration > 0 ? Math.round(time / duration * 1000) : 0;
  ui.clock.textContent = (time / 1000).toFixed(1) + " / " + (duration / 1000).toFixed(1) + " s";
  if (index !== lastEvent) {
    for (const [eventIndex, button] of eventButtons.entries()) {
      button.dataset.future = eventIndex > index;
      if (eventIndex === index) button.setAttribute("aria-current", "step");
      else button.removeAttribute("aria-current");
    }
    if (playing && eventButtons[index]) {
      const event = eventButtons[index].parentElement;
      const top = event.offsetTop - ui.eventList.offsetTop;
      const end = top + event.offsetHeight;
      if (end > ui.eventList.scrollTop + ui.eventList.clientHeight) {
        ui.eventList.scrollTop = end - ui.eventList.clientHeight;
      }
    }
    lastEvent = index;
  }
  if (request) return;
  const display = { runState: state.status, armA: state.armA, armB: state.armB, fixtureState: state.fixtureText };
  for (const [id, value] of Object.entries(display)) {
    if (ui[id].textContent !== value) ui[id].textContent = value;
  }
  ui.runState.dataset.tone = state.tone;
}

function renderEvents() {
  ui.eventList.replaceChildren();
  eventButtons = [];
  ui.eventCount.textContent = timeline.length + " 条";
  if (!timeline.length) {
    const item = document.createElement("li");
    item.className = "empty-event";
    item.textContent = "运行任务后查看授权、交接与验证事件。";
    ui.eventList.append(item);
    return;
  }
  for (const event of timeline) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    const stamp = document.createElement("time");
    const dot = document.createElement("i");
    const label = document.createElement("span");
    const actor = document.createElement("small");
    button.className = "event";
    button.type = "button";
    stamp.textContent = (event.time / 1000).toFixed(1) + " s";
    dot.className = "event-dot";
    dot.dataset.tone = event.tone;
    label.textContent = event.label;
    actor.textContent = event.agent;
    button.append(stamp, dot, label, actor);
    button.addEventListener("click", () => seekTo(event.time));
    item.append(button);
    ui.eventList.append(item);
    eventButtons.push(button);
  }
}

function refreshControls() {
  ui.seek.disabled = duration === 0 || request !== null;
  ui.playPause.disabled = duration === 0 || request !== null;
  ui.playPause.textContent = playing ? "暂停" : time > 0 && time >= duration ? "重播" : "播放";
  ui.start.disabled = request !== null || playing;
  ui.start.textContent = request ? "正在规划…" : "规划并运行";
  ui.backend.disabled = request !== null;
}

function pause() {
  if (raf) cancelAnimationFrame(raf);
  raf = 0;
  lastFrame = null;
  playing = false;
  refreshControls();
}

function tick(now) {
  if (!playing) return;
  if (lastFrame !== null) time = Math.min(duration, time + (now - lastFrame) * Number(ui.speed.value));
  lastFrame = now;
  render();
  if (time >= duration) pause();
  else raf = requestAnimationFrame(tick);
}

function play() {
  if (!duration) return;
  if (time >= duration) time = 0;
  playing = true;
  lastFrame = null;
  refreshControls();
  render();
  raf = requestAnimationFrame(tick);
}

function seekTo(value) {
  pause();
  time = value;
  render();
  refreshControls();
}

function clearTimeline() {
  pause();
  timeline = [];
  duration = 0;
  time = 0;
  lastEvent = -1;
  ui.planResult.hidden = true;
  renderEvents();
  render();
  refreshControls();
}

function reset() {
  if (request) {
    request.abort();
    request = null;
  }
  clearTimeline();
}

async function runTask(event) {
  event.preventDefault();
  if (request || playing) return;
  const instruction = ui.instruction.value.trim();
  if (!instruction) {
    ui.instruction.focus();
    return;
  }
  clearTimeline();
  const selectedCase = scenario;
  const endpoint = ui.backend.value;
  const payload = { instruction, scenario: selectedCase };
  if (endpoint === "plan") {
    drawScene(initialState(), true);
    payload.image = canvas.toDataURL("image/png");
    drawScene(initialState());
  }
  const controller = new AbortController();
  request = controller;
  const timer = setTimeout(() => controller.abort("timeout"), 180000);
  ui.runState.textContent = "正在规划";
  ui.runState.dataset.tone = "";
  refreshControls();
  try {
    const response = await fetch("/api/" + endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    const result = await response.json();
    if (request !== controller) return;
    if (!response.ok) throw new Error(result.error || "规划请求失败。");
    ui.planTarget.textContent = objects[result.target_color].label + "色工件 → " + result.slot + " 号槽";
    const inferenceTime = typeof result.inference_ms === "number"
      ? " · " + (result.inference_ms / 1000).toFixed(1) + " s" : "";
    ui.planMode.textContent = result.mode === "baseline" ? "规则基线" : result.mode + inferenceTime;
    ui.planDetail.textContent = result.detail;
    ui.planResult.hidden = false;
    ui.planResult.dataset.tone = "";
    timeline = makeTimeline(result, selectedCase);
    duration = timeline[timeline.length - 1].time;
    renderEvents();
    request = null;
    play();
  } catch (error) {
    if (request !== controller) return;
    request = null;
    ui.planTarget.textContent = "规划未执行";
    ui.planMode.textContent = endpoint === "baseline" ? "规则基线" : "本地模型";
    ui.planDetail.textContent = controller.signal.reason === "timeout"
      ? "等待本地模型超时，请检查推理服务后重试。"
      : error.message;
    ui.planResult.hidden = false;
    ui.planResult.dataset.tone = "stop";
    ui.runState.textContent = "规划失败";
    ui.runState.dataset.tone = "stop";
    refreshControls();
  } finally {
    clearTimeout(timer);
  }
}

ui.taskForm.addEventListener("submit", runTask);
ui.reset.addEventListener("click", reset);
ui.playPause.addEventListener("click", () => playing ? pause() : play());
ui.seek.addEventListener("input", () => seekTo(duration * Number(ui.seek.value) / 1000));
document.querySelectorAll("[data-example]").forEach((button) => {
  button.addEventListener("click", () => { ui.instruction.value = button.dataset.example; });
});
document.querySelectorAll("[data-case]").forEach((button, _index, buttons) => {
  button.addEventListener("click", () => {
    if (scenario === button.dataset.case) return;
    scenario = button.dataset.case;
    buttons.forEach((option) => option.setAttribute("aria-pressed", option === button));
    ui.scenarioNote.textContent = cases[scenario].note;
    reset();
  });
});
ui.backend.addEventListener("change", () => {
  const isBaseline = ui.backend.value === "baseline";
  if (isBaseline && !Object.values(objects).some((info) => ui.instruction.value.includes(info.label))) {
    ui.instruction.value = "请把蓝色工件装进 2 号槽。";
  }
});
reset();
