"""Build the offline-capable HTML handout from the public YuMi workbench."""

import json
from pathlib import Path
import re

from pack_replay import build_replay


DOCS = Path(__file__).resolve().parents[1] / "docs"
SITE = "https://xinchaoyi.github.io/yumi-dual-arm/"
DATASETS = ("records", "measurements-all", "measurements-ignore",
            "measurements-pad", "measurements-async", "model-examples")


def replace_required(source, original, replacement):
    if source.count(original) != 1:
        raise ValueError(f"Expected one match in the workbench source: {original[:120]}")
    return source.replace(original, replacement, 1)


def inline_script(source):
    return "<script>\n" + re.sub(r"</script", r"<\\/script", source, flags=re.I) + "\n</script>"


def embedded_json(element_id, value):
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'<script type="application/json" id="{element_id}">{payload}</script>'


def build_assembly():
    path = DOCS / "assembly"
    html = (path / "index.html").read_text(encoding="utf-8")
    html = replace_required(html, '<html lang="zh-CN">', '<html lang="zh-CN" class="embedded">')
    html = replace_required(html, '<link rel="stylesheet" href="./style.css">',
                            "<style>\n" + (path / "style.css").read_text(encoding="utf-8") + "\n</style>")
    html = replace_required(html, '<script src="./app.js" defer></script>', "")
    html = replace_required(html, "</body>", inline_script((path / "app.js").read_text(encoding="utf-8")) + "\n</body>")
    return html


def build_dashboard_script():
    script = (DOCS / "vm.js").read_text(encoding="utf-8")
    for target, replacement in (
        ('fetch("./data/records.json", { cache: "no-store" })', 'readArchive("records")'),
        ('''fetch("./data/measurements-" + selectedMethod + ".json", {
      cache: "no-store", signal: request.signal,
    })''', 'readArchive("measurements-" + selectedMethod)'),
        ('fetch("./data/model-examples.json")', 'readArchive("model-examples")'),
    ):
        script = replace_required(script, target, replacement)
    return script + """

function readArchive(name) {
  const element = document.getElementById("archive-" + name);
  if (!element) throw new Error("该归档数据暂不可用。");
  return new Response(element.textContent);
}

const simulationLoader = new IntersectionObserver((entries, observer) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    const frame = entry.target;
    observer.unobserve(frame);
    const archive = document.getElementById(frame.dataset.embedded);
    frame.srcdoc = JSON.parse(archive.textContent);
    archive.remove();
  }
}, { rootMargin: "250px" });

document.querySelectorAll("iframe[data-embedded]").forEach(frame => simulationLoader.observe(frame));
document.getElementById("downloadDemo").hidden = location.protocol === "file:";
"""


def main():
    html = (DOCS / "index.html").read_text(encoding="utf-8")
    for target, replacement in (
        ('<link rel="stylesheet" href="./vm.css">',
         "<style>\n" + (DOCS / "vm.css").read_text(encoding="utf-8") + "\n</style>"),
        ('<script src="./vm.js" defer></script>', '<link rel="icon" href="data:,">'),
        ('<title>YuMi 双臂控制与调试</title>', '<title>YuMi 双臂控制与调试 · 单文件演示</title>'),
        ('<a href="./report.pdf">课程报告</a>', f'<a href="{SITE}report.pdf">课程报告</a>'),
        ('<a class="single-link" href="./single.html">单文件演示</a>',
         '<a id="downloadDemo" href="./single.html" download="YuMi-单文件演示.html">下载 HTML</a>'),
        ('src="./replay/?embed=1" title="YuMi 三维模型回放" loading="lazy"',
         'data-embedded="document-replay" title="YuMi 三维模型回放"'),
        ('src="./assembly/?embed=1" title="二维协作装配示例" loading="lazy"',
         'data-embedded="document-assembly" title="二维协作装配示例"'),
    ):
        html = replace_required(html, target, replacement)
    chunks = [embedded_json("archive-" + name,
                            json.loads((DOCS / "data" / f"{name}.json").read_text(encoding="utf-8")))
              for name in DATASETS]
    chunks.extend((
        embedded_json("document-assembly", build_assembly()),
        embedded_json("document-replay", build_replay(DOCS / "replay")),
        inline_script(build_dashboard_script()),
        "</body>",
    ))
    final = DOCS / "single.html"
    final.write_text(replace_required(html, "</body>", "\n".join(chunks)), encoding="utf-8", newline="\n")
    print(f"{final.name}: {final.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
