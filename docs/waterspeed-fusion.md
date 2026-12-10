# Waterspeed 构图与机位对照

这个实验把 Coach 的 Blender 环绕动作与 HK 的主体观测和构图容差、LMH 的 Basic 控制器接在同一个 Waterspeed 场景。几何辅助控制按方位、高度和水平半径分别产生小步动作。执行前检查动作能否减小对应误差，以及整车是否仍在画框内。候选动作不满足条件时恢复前一机位，再检查下一个候选动作。

## 公平比较的范围

- `coach_replay` 在 Blender 原样重放已记录的真实模型动作。本次不会重新请求模型。
- `lmh_basic` 使用仓库的 `goal_to_actions`、`apply_action` 和 Basic 构图容差，观测改用同场景车身网格的投影。仓库原有的远端执行器和 VLM 测量由本地实验适配器替换。
- `fusion_pose` 使用同一套投影观测和构图容差，并额外读取可信目标机位来生成车辆轨道动作。这一组属于已知机位辅助实验。只有目标图片时，仍需独立评估能否从图像可靠确定车辆的前后关系与纠偏方向。

三个方法以同一个 A/B 场景和镜头设置为起点，用同一份目标机位数据评分。构图通过使用仓库默认的归一化中心和高度占比容差。机位通过要求环绕方位差不超过 8°、世界高度差不超过 0.20 场景单位、水平半径差不超过 0.20 场景单位。旋转和平移误差也会写入报告，供进一步核对。投影取车身网格在画面上的外接框，未测试遮挡和通用主体识别。

## 本地运行

[下载原 Coach 归档](assets/coach-original.zip)，解压到新建的本地 `coach_virtual/coach/` 目录。归档包含原 Coach 源码和 Waterspeed 示例场景、A/B 帧及参考位姿。归档 SHA-256 为 `2349d12774e3d8bd78e0f3c432c6d9b1e645c5f094219fcd3b8fe0cad3668267`。

重跑三方对照时，`coach_virtual/` 还应包含 `waterspeed-qwen-auto/trace.jsonl`、`waterspeed-qwen-verified/trace.jsonl` 和 `waterspeed-qwen-reverse-check/trace.jsonl`。历史运行日志和生成的结果保留在本地。

```powershell
$coachRoot = (Resolve-Path -LiteralPath '..\coach_virtual').Path
$scene = Join-Path $coachRoot 'coach\samples\waterspeed\Waterspeed_camera_demo.blend'
$worker = (Resolve-Path -LiteralPath 'scripts\waterspeed_compare.py').Path
$output = Join-Path $coachRoot 'waterspeed-local-results'
blender --background --factory-startup --disable-autoexec $scene --python-exit-code 1 --python $worker -- --coach-root $coachRoot --output $output --resolution 40 --max-steps 8
```

输出包含历史复判 `offline_review.json`、六组结果的 `comparison.json`，以及每组的 `trajectory.json` 和最终 `final.png`。动作候选和评分使用 Blender 投影，最后一帧由 Blender 实际渲染。

单独运行融合控制器时，在上述命令后加 `--method fusion_pose --route A_to_B` 或 `--method fusion_pose --route B_to_A`。此模式只需要 Coach 模块、Waterspeed 场景和参考位姿，不读取历史日志。

## 已运行的本地对照

以下为 Blender 5.3 的单次本地对照。每个方向运行三个方法，均输出了最终帧。

| 方法 | A→B 方位差 | B→A 方位差 | A→B / B→A 高度差 | 动作数 |
|---|---:|---:|---:|---:|
| Coach 历史动作重放 | 25.86° | 5.86° | 0.72 / 0.72 | 2 / 2 |
| LMH Basic 搭配本地网格观测 | 100.86° | 100.86° | 0.72 / 0.72 | 1 / 1 |
| 融合，已知目标机位 | <0.001° | <0.001° | 0 / 0 | 5 / 5 |

两条融合路线均通过预设的机位和构图阈值。Basic 两条路线均达到自身的二维构图阈值。B→A 的融合路线有一次预检拒绝，提前升高相机会让车身出框，控制器改为先增加半径再升高。该结果量化的是已知机位辅助，无法外推到从单张目标图反推机位的精度。
