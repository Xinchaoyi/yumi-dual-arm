"""Start the local YuMi analysis page and optional pretrained model."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener
import webbrowser

from review_backend import REVIEW_MODEL, REVIEW_URL


ROOT = Path(__file__).resolve().parent
LOGS = ROOT / "logs"
HTTP = build_opener(ProxyHandler({}))
PAGE_PORT = 8875
PAGE_URL = f"http://127.0.0.1:{PAGE_PORT}"
MODEL_URL = "http://127.0.0.1:8766"
MODEL_ALIAS = "Qwen3-VL-2B-Instruct"


def read_status(url):
    try:
        with HTTP.open(url, timeout=0.6) as response:
            return json.load(response)
    except (OSError, ValueError):
        return {}


def launch(command, name, url, field, expected):
    if read_status(url).get(field) == expected:
        return
    LOGS.mkdir(exist_ok=True)
    with (LOGS / f"{name}.log").open("wb") as log:
        process = subprocess.Popen(
            [str(item) for item in command],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and process.poll() is None:
        if read_status(url).get(field) == expected:
            return
        time.sleep(0.35)
    if process.poll() is None:
        process.terminate()
    raise RuntimeError(f"{name} 启动失败，日志位于 {LOGS / (name + '.log')}")


def model_command(alias, port, filename, projection_name=None, context_size=4096):
    executable = ROOT / "runtime" / "llama-server.exe"
    weights = ROOT / "weights" / filename
    projection = ROOT / "weights" / projection_name if projection_name else None
    for path in filter(None, (executable, weights, projection)):
        if not path.is_file():
            raise FileNotFoundError(path)
    devices = subprocess.run(
        [str(executable), "--list-devices"], cwd=ROOT,
        capture_output=True, text=True, errors="replace", timeout=20,
    )
    accelerated = re.search(r"(Vulkan\d+):[^\n]*(?:NVIDIA|AMD Radeon RX)", devices.stdout + devices.stderr)
    backend_args = ["--device", accelerated.group(1), "-ngl", "99"] if accelerated else ["-ngl", "0"]
    vision_args = ["--mmproj", projection] if projection else []
    return [
        executable, "-m", weights, *vision_args, *backend_args,
        "-c", str(context_size), "-np", "1", "--host", "127.0.0.1", "--port", str(port),
        "--alias", alias,
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-model", action="store_true", help="Open trace analysis by itself.")
    parser.add_argument("--no-open", action="store_true", help="Start services without opening a tab.")
    args = parser.parse_args()
    if not args.without_model and read_status(f"{MODEL_URL}/health").get("status") != "ok":
        launch(model_command(
            MODEL_ALIAS, 8766, "Qwen3VL-2B-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
        ), "model", f"{MODEL_URL}/health", "status", "ok")
    launch([sys.executable, ROOT / "server.py", "--port", str(PAGE_PORT)], "web",
           f"{PAGE_URL}/api/health", "application", "yumi")
    if not args.without_model and read_status(f"{REVIEW_URL}/health").get("status") != "ok":
        try:
            launch(model_command(
                REVIEW_MODEL, 8768, "qwen2.5-3b-instruct-q4_k_m.gguf", context_size=8192
            ), "review", f"{REVIEW_URL}/health", "status", "ok")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"第二模型尚未启动：{error}", file=sys.stderr, flush=True)
    print(f"YuMi 调试台已启动：{PAGE_URL}", flush=True)
    if not args.no_open:
        webbrowser.open(PAGE_URL)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from error
