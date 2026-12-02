"""Serve the local dual robot arm simulation and its planning endpoints."""

import argparse
import base64
import binascii
import csv
import json
import math
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from review_backend import METHODS, ReviewUnavailable, explain, validate_request


ROOT = Path(__file__).resolve().parent
VM_RECORDS = ROOT.parent / "虚拟机验证"
VM_SHARED = Path(os.environ.get("YUMI_VM_SHARED", str(VM_RECORDS / "虚拟机共享记录")))
VIEWER_ROOT = ROOT.parents[1] / "docs" / "replay"
ASSETS = {
    "/": (ROOT / "vm.html", "text/html; charset=utf-8"),
    "/assembly": (ROOT / "index.html", "text/html; charset=utf-8"),
    "/vm.css": (ROOT / "vm.css", "text/css; charset=utf-8"),
    "/vm.js": (ROOT / "vm.js", "text/javascript; charset=utf-8"),
    "/style.css": (ROOT / "style.css", "text/css; charset=utf-8"),
    "/app.js": (ROOT / "app.js", "text/javascript; charset=utf-8"),
    "/replay/": (VIEWER_ROOT / "index.html", "text/html; charset=utf-8"),
    "/replay/style.css": (VIEWER_ROOT / "style.css", "text/css; charset=utf-8"),
    "/replay/assets/kth_yumi.urdf": (VIEWER_ROOT / "assets/kth_yumi.urdf", "application/xml"),
    "/replay/assets/ros_case.csv": (VIEWER_ROOT / "assets/ros_case.csv", "text/csv; charset=utf-8"),
}
for script in (
    "replay.js",
    "vendor/three/build/three.module.min.js",
    "vendor/three/build/three.core.min.js",
    "vendor/three/examples/jsm/controls/OrbitControls.js",
    "vendor/three/examples/jsm/loaders/STLLoader.js",
):
    ASSETS[f"/replay/{script}"] = (VIEWER_ROOT / script, "text/javascript; charset=utf-8")
for mesh in (VIEWER_ROOT / "assets/meshes").glob("*.stl"):
    ASSETS[f"/replay/assets/meshes/{mesh.name}"] = (mesh, "model/stl")
COLORS = {"red": "红", "blue": "蓝", "green": "绿"}
SCENARIOS = {"normal", "occlusion", "timeout"}
MAX_BODY = 2_000_000
PNG_HEADER = b"\x89PNG\r\n\x1a\n"
PNG_PREFIX = "data:image/png;base64,"
SCENARIO_CONFIG = VM_RECORDS / "主机矩阵复算" / "工况参数.json"
JOINT_MODEL = VIEWER_ROOT / "assets" / "kth_yumi.urdf"


def trace_rows(path):
    fields = ("sample", "model_time_s", "monotonic_time_s", "round_trip_ms",
              "p_o_m", "F_N", "h_L", "h_R", "u_L_m", "u_R_m", "v_L_m", "v_R_m",
              "gripper_l_joint", "gripper_l_joint_m", "gripper_r_joint", "gripper_r_joint_m")
    joints = tuple(f"yumi_joint_{joint}_{side}" for side in "lr" for joint in range(1, 8))
    output = {method: [] for method in ("ignore", "pad", "async")}
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            method = row.get("method")
            if method not in output:
                continue
            clean = {}
            for field in (*fields, *joints):
                raw = row.get(field)
                if raw:
                    value = float(raw)
                    if math.isfinite(value):
                        clean[field] = value
            output[method].append(clean)
    if not all(output.values()) or not all(
        "model_time_s" in row and "F_N" in row and "p_o_m" in row
        for rows in output.values() for row in rows
    ):
        raise ValueError("CSV 缺少三种策略或关键采样列。")
    return output


def vm_results():
    archived = VM_RECORDS / "本次运行"
    shared_runs = VM_SHARED.glob("run-*") if VM_SHARED.is_dir() else ()
    candidates = [path for path in (*shared_runs, archived) if path.is_dir()
                  and all((path / name).is_file() for name in
                          ("summary.json", "ros_case.csv", "environment.txt"))]
    newest = sorted(candidates, key=lambda path: (path / "summary.json").stat().st_mtime, reverse=True)
    for record in newest:
        try:
            summary = json.loads((record / "summary.json").read_text(encoding="utf-8-sig"))
            trace = trace_rows(record / "ros_case.csv")
            if summary.get("samples") != sum(map(len, trace.values())):
                continue
            environment = (record / "environment.txt").read_text(encoding="utf-8-sig")
            return {"source": "live", "run": record.name, "summary": summary,
                    "trace_source": "本次虚拟机采样 CSV", "trace": trace, "environment": environment}
        except (OSError, ValueError, AttributeError):
            continue
    summary = json.loads((VM_RECORDS / "已有记录.json").read_text(encoding="utf-8-sig"))
    return {"source": "archived", "run": "已有虚拟机记录", "summary": summary,
            "trace_source": "Windows 主机矩阵复算", "environment": (VM_RECORDS / "已有环境.txt").read_text(encoding="utf-8-sig"),
            "trace": trace_rows(VM_RECORDS / "主机矩阵复算" / "ros_case.csv")}


def measured_parameters(record, method, sample=None):
    from measurements import measurement_catalog

    try:
        config = json.loads(SCENARIO_CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        config = None
    limits = {}
    try:
        joints = ElementTree.parse(JOINT_MODEL).getroot().findall("joint")
        limits = {
            joint.attrib["name"]: (float(limit.attrib["lower"]), float(limit.attrib["upper"]))
            for joint in joints
            if (limit := joint.find("limit")) is not None
            and "lower" in limit.attrib and "upper" in limit.attrib
        }
    except (OSError, ValueError, ElementTree.ParseError):
        pass
    return measurement_catalog(record, method, sample, config=config, limits=limits)


def baseline_plan(instruction):
    colors = [color for color, chinese in COLORS.items()
              if chinese in instruction or re.search(rf"\b{color}\b", instruction, re.I)]
    slots = set()
    for digit, aliases in {
        1: ("一号", "左侧", "最左", "左边"),
        2: ("二号", "中间", "中央"),
        3: ("三号", "右侧", "最右", "右边"),
    }.items():
        if any(alias in instruction for alias in aliases) or re.search(
            rf"(?:槽位\s*{digit}(?!\d)|(?<!\d){digit}\s*(?:号|#|槽)|\bslot\s*{digit}\b)",
            instruction,
            re.I,
        ):
            slots.add(digit)
    if len(colors) != 1 or len(slots) != 1:
        raise ValueError("规则基线需要一个明确的颜色与槽位，例如‘将蓝色工件装入 2 号槽’。")
    slot = slots.pop()
    return {"target_color": colors[0], "slot": slot,
            "detail": f"按指令中的颜色与槽号匹配到{COLORS[colors[0]]}色工件和 {slot} 号槽。",
            "mode": "baseline"}


def validate_input(data, needs_image):
    if not isinstance(data, dict):
        raise ValueError("请求应为 JSON 对象。")
    instruction = data.get("instruction")
    if not isinstance(instruction, str) or not 1 <= len(instruction.strip()) <= 160:
        raise ValueError("请输入 1 到 160 字的装配指令。")
    scenario = data.get("scenario")
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise ValueError("请选择可用的仿真场景。")
    clean = {"instruction": instruction.strip(), "scenario": scenario}
    if needs_image:
        image = data.get("image")
        if not isinstance(image, str) or not image.startswith(PNG_PREFIX):
            raise ValueError("模型规划需要 PNG 工位截图。")
        try:
            decoded = base64.b64decode(image[len(PNG_PREFIX):], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("工位截图编码无效。") from exc
        if not decoded.startswith(PNG_HEADER):
            raise ValueError("工位截图格式无效。")
        clean["image"] = image
    return clean


def validate_model_output(result):
    if not isinstance(result, dict):
        raise ValueError("模型返回的规划格式无效。")
    color, slot = result.get("target_color"), result.get("slot")
    if not isinstance(color, str) or color not in COLORS or type(slot) is not int or not 1 <= slot <= 3:
        raise ValueError("模型规划的颜色或槽位超出工位范围。")
    mode = result.get("mode")
    if not isinstance(mode, str) or not mode.strip() or mode == "baseline":
        raise ValueError("模型规划缺少有效的推理方式标识。")
    detail = result.get("detail", "")
    clean = {"target_color": color, "slot": slot, "mode": mode[:100],
             "detail": detail[:500] if isinstance(detail, str) else ""}
    inference_ms = result.get("inference_ms")
    if type(inference_ms) in {int, float} and 0 <= inference_ms < 86_400_000:
        clean["inference_ms"] = inference_ms
    return clean


class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, result):
        self.send_data(status, json.dumps(result, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/vm-measurements":
            method = parse_qs(url.query).get("method", ["all"])[0]
            if method not in {"all", *METHODS}:
                self.send_json(400, {"error": "请选择有效的控制策略。"})
                return
            try:
                self.send_json(200, measured_parameters(vm_results(), method))
            except (OSError, KeyError, ValueError) as exc:
                self.log_error("Measurement catalog unavailable: %s", exc)
                self.send_json(503, {"error": "当前记录暂时无法生成参数清单。"})
            return
        if self.path == "/api/health":
            self.send_json(200, {"ok": True, "application": "yumi", "model_bridge": (ROOT / "model_backend.py").is_file()})
        elif self.path == "/api/vm-results":
            try:
                self.send_json(200, vm_results())
            except (OSError, ValueError) as exc:
                self.send_json(503, {"error": f"未读取到可用的 YuMi 记录：{exc}"})
        elif url.path in ASSETS:
            path, content_type = ASSETS[url.path]
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                self.send_json(404, {"error": "页面资源不存在。"})
            else:
                self.send_data(200, data, content_type)
        elif self.path == "/favicon.ico":
            self.send_data(204, b"", "image/x-icon")
        else:
            self.send_json(404, {"error": "页面不存在。"})

    def do_POST(self):
        if self.path not in {"/api/plan", "/api/baseline", "/api/vm-diagnose", "/api/vm-explain"}:
            self.send_json(404, {"error": "接口不存在。"})
            return
        needs_image = self.path == "/api/plan"
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求大小无效。")
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/vm-explain":
                payload = validate_request(data)
                try:
                    record = vm_results()
                    catalog = (
                        measured_parameters(record, payload["method"], payload["sample"])
                        if payload["focus"] == "measurements" else None
                    )
                    result = explain(payload, record, catalog)
                except ReviewUnavailable as exc:
                    self.send_json(503, {"error": str(exc)})
                except (OSError, KeyError, TypeError) as exc:
                    self.log_error("YuMi evidence unavailable: %s", exc)
                    self.send_json(503, {"error": "当前 YuMi 记录缺少复核所需的字段。"})
                else:
                    self.send_json(200, result)
                return
            if self.path == "/api/vm-diagnose":
                instruction = data.get("instruction") if isinstance(data, dict) else None
                if not isinstance(instruction, str) or not 1 <= len(instruction.strip()) <= 160:
                    raise ValueError("请输入 1 到 160 字的诊断问题。")
                self.diagnose({"instruction": instruction.strip()})
                return
            payload = validate_input(data, needs_image)
            if not needs_image:
                self.send_json(200, baseline_plan(payload["instruction"]))
                return
        except (UnicodeDecodeError, ValueError) as exc:
            self.send_json(400, {"error": str(exc)})
            return

        try:
            from model_backend import plan
        except ImportError as exc:
            self.send_json(503, {"error": "本地模型桥接尚未就绪，请检查 model_backend.py。"})
            self.log_error("Model bridge import failed: %s", exc)
            return

        try:
            result = validate_model_output(plan(payload))
        except Exception as exc:
            self.send_json(502, {"error": f"本地模型规划失败：{exc}"})
            return
        self.send_json(200, result)

    def diagnose(self, payload):
        try:
            from model_backend import diagnose
        except ImportError:
            self.send_json(503, {"error": "本地诊断模型桥接尚未就绪。"})
            return
        try:
            result = diagnose(payload)
        except (RuntimeError, ValueError) as exc:
            self.send_json(502, {"error": f"本地模型诊断失败：{exc}"})
            return
        self.send_json(200, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8875)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"双机械臂仿真：http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
