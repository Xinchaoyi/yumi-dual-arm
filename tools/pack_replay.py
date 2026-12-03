"""Package the public YuMi Three.js replay for a standalone HTML document."""

from base64 import b64encode
from gzip import compress
import json
from pathlib import Path
import re


THREE = Path("vendor/three")
MODULES = (
    ("core", THREE / "build/three.core.min.js"),
    ("three", THREE / "build/three.module.min.js"),
    ("orbit", THREE / "examples/jsm/controls/OrbitControls.js"),
    ("stl", THREE / "examples/jsm/loaders/STLLoader.js"),
    ("replay", Path("replay.js")),
)
DEPENDENCIES = {
    "./three.core.min.js": "core",
    "three": "three",
    "three/addons/controls/OrbitControls.js": "orbit",
    "three/addons/loaders/STLLoader.js": "stl",
}
MODULE_IMPORT = re.compile(r"""(\bfrom\s*)(['"])([^'"]+)\2""")
BOOTSTRAP = r"""
(async () => {
  const archive = JSON.parse(document.getElementById("embedded-replay-files").textContent);
  document.getElementById("embedded-replay-files").remove();

  async function decompress(encoded) {
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    const decompressed = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(decompressed).arrayBuffer();
  }

  const decoder = new TextDecoder();
  globalThis.readYuMiReplayAsset = async (path) => {
    const file = archive.assets[path];
    if (!file) throw new Error("缺少三维回放资源 " + path);
    return decompress(file);
  };

  const urls = new Map();
  for (const [name, encoded] of Object.entries(archive.modules)) {
    const source = decoder.decode(await decompress(encoded)).replace(/__YUMI_MODULE_(\w+)__/g,
      (_, dependency) => {
        if (!urls.has(dependency)) throw new Error("缺少三维回放模块 " + dependency);
        return urls.get(dependency);
      });
    urls.set(name, URL.createObjectURL(new Blob([source], { type: "text/javascript" })));
  }
  await import(urls.get("replay"));
})().catch((error) => {
  document.getElementById("status").textContent = "三维回放加载失败。请在支持 WebGL 与 gzip 解压的浏览器打开。" + error.message;
  console.error(error);
});
"""


def compressed_text(content: bytes) -> str:
    return b64encode(compress(content, compresslevel=6, mtime=0)).decode("ascii")


def require_replace(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"Replay source layout changed near {old[:60]!r}")
    return text.replace(old, new)


def rewrite_replay(source: str) -> str:
    source = require_replace(
        source,
        """  const response = await fetch(path);
  if (!response.ok) throw new Error("无法载入 " + path);
  return response.text();""",
        """  return new TextDecoder().decode(await globalThis.readYuMiReplayAsset(path));""",
    )
    return require_replace(
        source,
        """loader.loadAsync("./assets/meshes/" + name)""",
        """globalThis.readYuMiReplayAsset("./assets/meshes/" + name).then((data) => loader.parse(data))""",
    )


def link_module(match: re.Match, current: str) -> str:
    prefix, quote, specifier = match.groups()
    name = DEPENDENCIES.get(specifier)
    # Addon documentation contains import examples naming that addon itself.
    if not name or name == current:
        return match[0]
    return f"{prefix}{quote}__YUMI_MODULE_{name}__{quote}"


def build_replay(replay_dir: Path) -> str:
    """Return the complete embedded replay document, including all local assets."""
    modules = {}
    for name, file in MODULES:
        source = (replay_dir / file).read_text(encoding="utf-8")
        if name == "replay":
            source = rewrite_replay(source)
        module = MODULE_IMPORT.sub(lambda match: link_module(match, name), source)
        modules[name] = compressed_text(module.encode("utf-8"))

    assets = replay_dir / "assets"
    files = [assets / "kth_yumi.urdf", assets / "ros_case.csv", *sorted((assets / "meshes").glob("*.stl"))]
    mesh_names = set(re.findall(r"""filename=['"][^'"]*/([^/'"]+\.stl)['"]""",
                               files[0].read_text(encoding="utf-8")))
    if not mesh_names or not mesh_names.issubset({file.name for file in files[2:]}):
        raise ValueError("The URDF references missing STL meshes")
    encoded_assets = {
        f"./{file.relative_to(replay_dir).as_posix()}": compressed_text(file.read_bytes())
        for file in files
    }
    archive = json.dumps({"modules": modules, "assets": encoded_assets}, separators=(",", ":"))

    html = (replay_dir / "index.html").read_text(encoding="utf-8")
    html = require_replace(html, '<html lang="zh-CN">', '<html lang="zh-CN" class="embedded">')
    html = re.sub(r'  <script>if \(new URLSearchParams[^\n]+\n', "", html, count=1)
    html = re.sub(r'  <script type="importmap">.*?</script>\n', "", html, count=1, flags=re.S)
    css = (replay_dir / "style.css").read_text(encoding="utf-8")
    html = require_replace(html, '<link rel="stylesheet" href="./style.css">', f"<style>\n{css}\n  </style>")

    licenses = (
        ("KTH YuMi URDF/STL", (assets / "KTH-LICENSE.txt").read_text(encoding="utf-8")),
        ("Three.js", (replay_dir / THREE / "LICENSE").read_text(encoding="utf-8")),
    )
    license_text = "\n\n".join(f"{name}\n{body}" for name, body in licenses)
    html = re.sub(r"  <script>\s+if \(location\.protocol.*?</script>\n", "", html, count=1, flags=re.S)
    scripts = (
        f'<script type="text/plain" id="embedded-replay-licenses">\n{license_text}</script>\n'
        f'  <script type="application/json" id="embedded-replay-files">{archive}</script>\n'
        f"  <script>{BOOTSTRAP}</script>"
    )
    return require_replace(html, '<script type="module" src="./replay.js"></script>', scripts)
