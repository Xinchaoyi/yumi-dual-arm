import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";

const viewport = document.querySelector("#viewport");
const status = document.querySelector("#status");
const run = document.querySelector("#run");
const scrub = document.querySelector("#scrub");
const method = document.querySelector("#method");
const speed = document.querySelector("#speed");
const resetView = document.querySelector("#reset-view");
const timeOutput = document.querySelector("#time");
const positionOutput = document.querySelector("#position");
const forceOutput = document.querySelector("#force");
const delayOutput = document.querySelector("#delay");

async function loadText(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error("无法载入 " + path);
  return response.text();
}

function vector(text, fallback = "0 0 0") {
  return new THREE.Vector3(...(text || fallback).trim().split(/\s+/).map(Number));
}

function applyOrigin(group, origin) {
  if (!origin) return;
  group.position.copy(vector(origin.getAttribute("xyz")));
  const rpy = vector(origin.getAttribute("rpy"));
  // URDF uses Rz(yaw) * Ry(pitch) * Rx(roll).
  group.rotation.set(rpy.x, rpy.y, rpy.z, "ZYX");
}

async function loadRobot(urdfText) {
  const xml = new DOMParser().parseFromString(urdfText, "application/xml");
  const description = xml.documentElement;
  if (description.tagName !== "robot") throw new Error("URDF 格式无法解析。");

  const materials = new Map();
  for (const entry of description.querySelectorAll(":scope > material")) {
    const rgba = entry.querySelector("color").getAttribute("rgba").split(/\s+/).map(Number);
    const color = new THREE.Color().setRGB(rgba[0], rgba[1], rgba[2], THREE.SRGBColorSpace);
    materials.set(entry.getAttribute("name"),
      new THREE.MeshStandardMaterial({ color, roughness: 0.57, metalness: 0.06 }));
  }
  const loader = new STLLoader();
  const meshes = new Map();
  const links = new Map();
  const loadVisuals = [];

  for (const entry of description.querySelectorAll(":scope > link")) {
    const group = new THREE.Group();
    group.name = entry.getAttribute("name");
    links.set(group.name, group);
    for (const visual of entry.querySelectorAll(":scope > visual")) {
      const source = visual.querySelector("geometry > mesh");
      if (!source) throw new Error("无法解析连杆的可视化网格 " + group.name);
      const name = source.getAttribute("filename").split("/").at(-1);
      if (!meshes.has(name)) meshes.set(name, loader.loadAsync("./assets/meshes/" + name));
      const material = materials.get(visual.querySelector("material").getAttribute("name"));
      loadVisuals.push(meshes.get(name).then((geometry) => {
        const mesh = new THREE.Mesh(geometry, material);
        applyOrigin(mesh, visual.querySelector("origin"));
        mesh.scale.copy(vector(source.getAttribute("scale"), "1 1 1"));
        group.add(mesh);
      }));
    }
  }

  const joints = new Map();
  const children = new Set();
  for (const entry of description.querySelectorAll(":scope > joint")) {
    const name = entry.getAttribute("name");
    const type = entry.getAttribute("type");
    const parent = links.get(entry.querySelector("parent").getAttribute("link"));
    const child = links.get(entry.querySelector("child").getAttribute("link"));
    const frame = new THREE.Group();
    applyOrigin(frame, entry.querySelector("origin"));
    parent.add(frame);
    frame.add(child);
    children.add(child.name);
    if (type !== "fixed") {
      const axis = vector(entry.querySelector("axis")?.getAttribute("xyz"), "1 0 0").normalize();
      joints.set(name, { type, axis, child });
    }
  }
  const root = [...links.values()].find((link) => !children.has(link.name));
  if (!root || joints.size !== 18) throw new Error("URDF 中的 YuMi 关节数不匹配。");
  await Promise.all(loadVisuals);
  return { root, joints, links };
}

function readTrace(csv, joints) {
  const [header, ...lines] = csv.trim().split(/\r?\n/);
  const columns = header.split(",");
  const ids = new Map(columns.map((label, index) => [label, index]));
  const numeric = ["sample", "model_time_s", "h_L", "h_R", "p_o_m", "F_N", ...joints.keys()];
  if (!numeric.every((key) => ids.has(key)) || !ids.has("method")) {
    throw new Error("CSV 缺少模型时间、输出或关节数据。");
  }
  const traces = new Map();
  for (const line of lines) {
    const cells = line.split(",");
    const name = cells[ids.get("method")];
    if (!traces.has(name)) traces.set(name, []);
    const row = Object.fromEntries(numeric.map((key) => [key, Number(cells[ids.get(key)])]));
    if (Object.values(row).some((value) => !Number.isFinite(value))) {
      throw new Error("CSV 含无法识别的数值。");
    }
    traces.get(name).push(row);
  }
  for (const name of ["ignore", "pad", "async"]) {
    const frames = traces.get(name);
    if (frames?.length !== 91 || frames.some((frame, i) => frame.sample !== i)) {
      throw new Error("CSV 缺少完整的 " + name + " 轨迹。");
    }
  }
  return traces;
}

function setFrame(robot, frame) {
  for (const [name, joint] of robot.joints) {
    const value = frame[name];
    if (joint.type === "prismatic") joint.child.position.copy(joint.axis).multiplyScalar(value);
    else joint.child.quaternion.setFromAxisAngle(joint.axis, value);
  }
}

async function main() {
  const [description, csv] = await Promise.all([
    loadText("./assets/kth_yumi.urdf"),
    loadText("./assets/ros_case.csv"),
  ]);
  const robot = await loadRobot(description);
  const traces = readTrace(csv, robot.joints);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#f5f8fd");
  const modelGroup = new THREE.Group();
  modelGroup.rotation.x = -Math.PI / 2;
  modelGroup.add(robot.root);
  scene.add(modelGroup);

  const floor = new THREE.GridHelper(2.25, 22, 0xa6b8cc, 0xd9e2ee);
  floor.position.set(0.18, -0.014, 0);
  scene.add(floor);
  scene.add(new THREE.HemisphereLight(0xfaffff, 0xa7b4c7, 2.0));
  const keyLight = new THREE.DirectionalLight(0xffffff, 2.1);
  keyLight.position.set(1.5, 2.3, 1.4);
  scene.add(keyLight);
  const fill = new THREE.DirectionalLight(0xd5e8ff, 0.9);
  fill.position.set(-1.0, 1.0, -1.2);
  scene.add(fill);

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  viewport.prepend(renderer.domElement);

  const camera = new THREE.PerspectiveCamera(35, 1, 0.015, 15);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0.15, 0.34, 0);
  camera.position.set(1.56, 0.89, 0.55);
  controls.minDistance = 0.5;
  controls.maxDistance = 4;
  controls.maxPolarAngle = 1.62;
  controls.update();
  controls.saveState();

  const tips = [
    { link: robot.links.get("gripper_l_base"), label: document.querySelector("#tip-l") },
    { link: robot.links.get("gripper_r_base"), label: document.querySelector("#tip-r") },
  ];
  const point = new THREE.Vector3();
  const projected = new THREE.Vector3();
  let width;
  let height;
  function render() {
    renderer.render(scene, camera);
    for (const tip of tips) {
      tip.link.getWorldPosition(point);
      // Convert Three.js Y-up world coordinates back to the model's Z-up coordinates.
      const coordinates = [point.x, -point.z, point.y].map((value) => value.toFixed(9));
      tip.label.title = coordinates.join(", ") + " m";
      projected.copy(point).project(camera);
      tip.label.hidden = Math.abs(projected.x) > 1 || Math.abs(projected.y) > 1 || projected.z > 1;
      tip.label.style.setProperty("--tip-x", (projected.x * 0.5 + 0.5) * width + "px");
      tip.label.style.setProperty("--tip-y", (-projected.y * 0.5 + 0.5) * height + "px");
    }
  }

  function resize() {
    width = viewport.clientWidth;
    height = viewport.clientHeight;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
    render();
  }

  let rows = traces.get(method.value);
  let selected = 0;
  let origin = 0;
  let playback = 0;
  function seek(index) {
    selected = index;
    const row = rows[selected];
    setFrame(robot, row);
    scrub.value = String(selected);
    timeOutput.value = row.model_time_s.toFixed(2) + " / "
      + rows.at(-1).model_time_s.toFixed(2) + " s";
    positionOutput.textContent = (row.p_o_m * 1000).toFixed(2) + " mm";
    const displayedForce = Math.abs(row.F_N) < 0.005 ? 0 : row.F_N;
    forceOutput.textContent = displayedForce.toFixed(2) + " N";
    delayOutput.textContent = row.h_L + " / " + row.h_R + " 步";
    render();
  }

  function pause() {
    cancelAnimationFrame(playback);
    playback = 0;
    run.textContent = "播放";
  }

  function tick(now) {
    const samplePeriod = rows[1].model_time_s;
    const elapsed = Math.max(0, (now - origin) * Number(speed.value) / 1000);
    const index = Math.min(rows.length - 1, Math.floor(elapsed / samplePeriod));
    if (index !== selected) seek(index);
    if (index === rows.length - 1) pause();
    else playback = requestAnimationFrame(tick);
  }

  run.addEventListener("click", () => {
    if (playback) {
      pause();
      return;
    }
    if (selected === rows.length - 1) seek(0);
    origin = performance.now() - 1000 * rows[selected].model_time_s / Number(speed.value);
    run.textContent = "暂停";
    playback = requestAnimationFrame(tick);
  });
  scrub.addEventListener("input", () => {
    pause();
    seek(Number(scrub.value));
  });
  method.addEventListener("change", () => {
    pause();
    rows = traces.get(method.value);
    seek(0);
  });
  speed.addEventListener("change", pause);
  resetView.addEventListener("click", () => controls.reset());
  controls.addEventListener("change", render);
  new ResizeObserver(resize).observe(viewport);
  resize();
  seek(0);

  for (const control of [run, scrub, method, speed, resetView]) control.disabled = false;
  status.hidden = true;
  document.documentElement.dataset.ready = "true";
}

main().catch((error) => {
  status.textContent = error.message || "无法启动三维回放。";
  console.error(error);
});
