# 异构输入时延下的 ABB YuMi 双臂协同控制与仿真调试

这是《人工智能大模型技术及应用》课程项目。调试台汇集三种时延策略的采样曲线与测量清单，并提供 YuMi 三维轨迹回放和二维协作装配。

- [老师可直接打开的单文件演示](https://xinchaoyi.github.io/yumi-dual-arm/single.html)
- [工作台网页版](https://xinchaoyi.github.io/yumi-dual-arm/)
- [演示链接二维码](docs/yumi-qr.png)
- [课程报告 PDF](docs/report.pdf)
- [LaTeX 源码与复核材料](materials/YuMi-LaTeX-source.zip)
- [导航适配训练与评估](local/微调技术说明.md)

## 在线演示

网页上方三个入口分别定位调试记录、三维模型回放和二维协作示例。调试记录包含三种策略共 273 个样本及各指标来源。三维回放读取 URDF、STL 和采样轨迹，可切换策略或定位采样点。二维工位用浏览器内的规则规划和协作状态机展示装配。诊断与复核区展示已有模型推理记录。GitHub Pages 提供静态网页，实时大模型通过下述本机版本运行。参考 [GitHub Pages 文档](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)。

单文件演示可直接打开，也可点击页首「下载 HTML」，双击下载的文件离线演示。三维回放使用浏览器的 WebGL。

## 本机复现

在 Windows 上使用 Python 3。克隆或下载本仓库后，保留 `docs` 和 `local` 的相对位置，以便本机台读取三维网格和轨迹。只使用曲线、三维回放和二维规则基线时，从仓库根目录执行以下命令。

```powershell
python .\local\演示\start_demo.py --without-model
```

实时推理需要预先配置运行时和模型权重。

1. 解压与显卡匹配的 Windows x64 llama.cpp 运行时，把 `llama-server.exe` 和随附 DLL 放入 `local/演示/runtime/`。课程演示用 [llama.cpp b12898](https://github.com/ggml-org/llama.cpp/releases/tag/b12898)。
2. 把 `Qwen3VL-2B-Instruct-Q4_K_M.gguf`、`mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf` 放入 `local/演示/weights/`。[Qwen3-VL 官方文件](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/tree/main)
3. 把 `qwen2.5-3b-instruct-q4_k_m.gguf` 放入同一目录。[Qwen2.5 官方文件](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/tree/main)
4. 双击 `local/启动YuMi演示.cmd`，进入 [本机实时推理调试台](http://127.0.0.1:8875/)。

可选的 ROS 2 复跑记录目录由 `YUMI_VM_SHARED` 指定，程序查找含 `summary.json`、`ros_case.csv` 和 `environment.txt` 的 `run-*` 子目录。

记录中的内力是矩阵模型输出，ROS 往返值来自原仿真摘要。课程报告附有回放和装配测试截图。三维模型和 Three.js 的来源许可证随 `docs/replay/` 中的资产提供。
