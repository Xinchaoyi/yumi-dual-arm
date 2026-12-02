# YuMi 诊断输出层训练

冻结现有 Qwen3-VL-2B-Instruct，调用本机 llama.cpp 获取四个类别字母的单 token 对数概率。对四项输入中心化，用训练集尺度归一化。仿射层包含 $4\times4$ 的权重和四个偏置，优化带权重向单位映射收缩的交叉熵。系统只在网页中选择一个只读诊断视图。

在输入分数有限且齐全时，运行时加载 parameters.json 执行该仿射层。模型不可用、分数缺失或参数不匹配会抛出 CalibrationUnavailable，调用方可退回已有诊断路径。

- corpus.jsonl 包含自拟训练集与独立措辞的留出文本。
- predictions.json 包含逐条实际模型输出、原始与训练后预测、输出层置信值及本机特征请求耗时。
- evaluation.json 记录训练超参数、交叉熵、准确率、宏 F1 和按标签顺序排列的混淆矩阵。
- parameters.json 是运行时使用的训练参数。如果重新训练，应先启动原本地模型服务。

在演示目录运行训练。离线训练需要 NumPy，诊断校准运行时使用 Python 标准库。

    python -B train_diagnosis_calibrator.py

留出集验证范围为上述四类中文视图选择。文中准确率基线是同一问题和同一模型分数的 argmax。采集时间包含本机推理请求和响应解析。置信值为四类归一化模型分数。
