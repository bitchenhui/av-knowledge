# PO-RTIntra：面向感知的码率分配与感兴趣区域潜变量优化

PO-RTIntra: Perception-Weighted Rate Allocation and ROI Latent Optimization on DCVC-RT Intra · CLIC 2025 challenge white paper · [原文](https://openreview.net/forum?id=YbtmhIfoyo)

## 方法

以 DCVC-RT Intra 为骨干，结合递进训练、复合感知目标与 Relativistic PatchGAN。推理时 HP-ILP 按感知收益分配跨图像预算，ROI-LRDO 固定网络、用 ROI 加权的失真代价在线细调潜变量 [p.2](https://openreview.net/pdf?id=YbtmhIfoyo#page=2)[p.3](https://openreview.net/pdf?id=YbtmhIfoyo#page=3)[p.4](https://openreview.net/pdf?id=YbtmhIfoyo#page=4)。

## 编码路径

`感知训练后的 DCVC-RT Intra → 为图像生成率失真候选 → HP-ILP 跨图像选率`。ROI-LRDO 是另一层决策，在选定工作点对重点区域做潜变量迭代 [p.2](https://openreview.net/pdf?id=YbtmhIfoyo#page=2)[p.3](https://openreview.net/pdf?id=YbtmhIfoyo#page=3)[p.4](https://openreview.net/pdf?id=YbtmhIfoyo#page=4)。

## 来源日期

条目日期使用 [CLIC 2025 mini-workshop 举办日](https://archive.compression.cc/2025/)。

## 关键结果

- HP-ILP 在数据集总码率约束下为每张图选择一个码率候选，目标为加权的感知质量收益。 [§II-C、图 4、式 (4)](https://openreview.net/pdf?id=YbtmhIfoyo#page=3)
- ROI-LRDO 用显著性或人工标注生成 ROI 掩码，以 SGA 优化潜变量，在线目标含码率项和 ROI 加权的 MSE、LPIPS。 [算法 1、式 (5)](https://openreview.net/pdf?id=YbtmhIfoyo#page=4)
- 表 I 给出 PO-RTIntra 和 Pro 分别为 45.5M、78.7M 参数。单张 NVIDIA L4 上，32 张 2K 验证图的解码总时间分别为 25/19 s 和 32/22 s（合成变换采用 fp32/fp16）。 [表 I](https://openreview.net/pdf?id=YbtmhIfoyo#page=3)
- 在 CLIC 2025 的 30 张 2K 测试图上报告 LPIPS 和 DISTS。图 5 的 PO-RTIntra/Pro 曲线未启用 LRDO，ROI-LRDO 的效果另见定性对比。 [§III-A 至 C、图 5](https://openreview.net/pdf?id=YbtmhIfoyo#page=5)

## 适用范围

白皮书的主要评估是感知质量，每种骨干分别训练三个模型覆盖三个目标码率点，不能用作整图 RGB-PSNR 提升或单权重连续码率的实验证据。ROI-LRDO 需在线迭代，额外编码开销要单测 [p.4](https://openreview.net/pdf?id=YbtmhIfoyo#page=4)[p.5](https://openreview.net/pdf?id=YbtmhIfoyo#page=5)。
