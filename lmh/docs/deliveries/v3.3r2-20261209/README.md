# LMH 工具交付包 v3.3r2（2026-12-09，v3.3 + HK 验收修复）

本包是**完整文件交付**，不是补丁。以本包为准，不要在 v3.2 / v3.1 / v3.3 或更早的 r2 补丁上再叠加任何东西。

v3.3 = v3.2 + 分项容差 + 自适应步长（HK 12-03 定稿、12-09 确认 §6.6 第 4~6 项）。
**v3.3r2 = v3.3 + HK 验收反馈 V33-1 修复**（非有限中间结果 → invalid）与
**V33-2 ch_min 口径裁定**（允许下调，风险由调用方承担）。V33-3 确认无代码改动。
设计全文见《goal_to_actions优化提案_20261203.md》§6（v3）。**其余接口全部维持冻结**。

## 0-a. 相对 v3.3 改了什么（v3.3r2，只有 dolly 除法通路）

- **非有限中间结果 → invalid**（HK 2026-12-09 V33-1）：dolly 死拍式除法前查分母
  （`dolly_c=5e-324` 等极端系数令 `c·ch²` 下溢为 0 → 原先抛 ZeroDivisionError）、
  除法后查结果（`dolly_c=1e-320` 时溢出 inf → 原先被截成 0.5 返回 ok），
  两种情形均显式 invalid。默认参数不触发；pan/tilt 无除法且乘积不可能超 float 上限，不加死代码。
- **ch_min 允许下调**（V33-2 裁定）：低于默认 0.02 不在参数校验层拒绝，下调后小主体
  dolly 放行；死拍式拟合数据不含 ch<0.02 区间，精度风险由调用方承担。
  HK 适配层仍可只开放 mode/dolly_max。
- 自测 **PASS 146 / FAIL 0**（142 → 146，新增 G-j 段：HK 两个复现场景 + ToolError 口径 +
  ch_min 下调放行）。

## 0. 相对 v3.2 改了什么（全部集中在 `goal_to_actions`）

### 分项容差（新可选参数，默认值即定稿值）

| 轴 | 判定 | 默认 |
|---|---|---|
| 位置 dx / dy | `\|dx\|、\|dy\| <= center_tol`（绝对） | `center_tol=0.02` |
| 大小 dh | `\|dh\| <= max(size_tol_abs, size_tol_rel × th)`（相对目标占比） | `size_tol_abs=0.01`、`size_tol_rel=0.08` |

旧的单一 0.05 绝对死区在 th≈0.28 时等于约 18% 相对误差（HK 真实闭环实测到的现象），故作废。
v3.2 行为用 `center_tol=0.05, size_tol_abs=0.05, size_tol_rel=0` 完整复现（G1/G3 对照组用）。

### 自适应步长（新可选参数 `step_policy`，mode 默认 adaptive）

- pan/tilt：常数增益 **45° / 42°** 每占比（HK 数据局部逆响应 49.5 / 45.1 的 91% / 93%）
- dolly：状态相关死拍式 **S·\|dh\|/(c·ch²)**，c=0.35（响应 ∝ ch²，针孔模型推论，
  HK 任务 E 十步拟合算术均值 0.35279 / 最小二乘 0.35539）、S=0.9
- 输出 = `round(clamp(prop, min, max), 3)`，**舍入后再查一次上下界**（上限 0.5006 不得变成 0.501），
  舍入不把动作归零；`min <= max` 参数校验期强制
- `dolly_max` 默认 **0.5** = 末端细调 + 容差修复，不承诺加快远景推进（HK 回放：任务 E 十个状态
  全部饱和 >0.5）；1.0 / 1.5 / 2.0 是**待你批准的显式实验参数**——场景许可的上限不等于默认采用的上限
- `ch < 0.02`（CH_MIN）且需要 dolly 时整次显式 invalid（不用 epsilon 伪装测量）；pan/tilt 不误拦；
  ch_min 允许下调（低于 0.02 的精度风险由调用方承担，v3.3r2 裁定）
- cap-to-error 已删除（自适应公式下比例步恒小于 cap，数学空洞——HK 复核指出，已核实）；
  限幅降低过冲风险但不保证无过冲（原始比例步可能已高估所需距离，截断后仍可能过调）
- `mode="fixed"` 复现 v3.2 步长（pan/tilt ±5°、dolly ±0.5），供对照组

### 对照矩阵（组名 G1~G4，与摄影任务 C/D/E/F 字段分开记录）

| 实验组 | 步长 | 容差 | 归因 |
|---|---|---|---|
| G1 | 固定 | 旧 0.05 | v3.2 基线（任务 C/D/E/F 已有） |
| G2 | 自适应 | 旧 0.05 | 步长净效果（任务 E：**默认上限下预期与 G1 无差异**，可验证） |
| G3 | 固定 | 新分项 | 容差净效果（任务 C） |
| G4 | 自适应 | 新分项 | v3.3 完整版（Demo 形态） |

四组固定相同 requirements / 初态 / 目标 / 预算。

### 自测

`python selftest.py` → **PASS 146 / FAIL 0**（v3.2 为 106，v3.3 新增 36 条，v3.3r2 新增 G-j 4 条）。
新增覆盖：clamp 三段、舍入护栏 0.5006 用例、min≤max 校验、ch<0.02 边界（含"不需 dolly 不误拦"）、
dolly_max 显式参数、step_policy 八种非法值、fixed 复现、E 回放（ch=0.207/dh=0.1465 → 8.788 截 0.5）、
任务 C 的 17.91% 与 E 的 9.94% 口径不再混用（分项容差独立判定）、
非有限中间结果（dolly_c=5e-324 下溢 / 1e-320 溢出 → invalid，HK V33-1 复现）、ch_min 下调放行。

---

### 相对 v3.1 的上一轮修正（保留说明，便于回溯）
`_case_scene_map` 先校验表头四列（`case_id / scene / scene_config / availability`），
`_resolve_scene` 要求 `availability == "available"`（空值也拒）。正式 `data/manifest.csv` 未改动。

## 1. 落位

| 包内文件 | 覆盖到你树里的位置 |
|---|---|
| `agent_tools.py` | `agent_tools.py` |
| `selftest.py` | `selftest.py` |
| `interfaces/tools.json` | `interfaces/tools.json` |
| `interfaces/tools.zh.json` | `interfaces/tools.zh.json` |
| `docs/interface-replies.md` | `docs/接口问题回复.md`（内容与之对应；打包时用 ASCII 名只为压缩包预览不乱码） |

`scenes/simple/scene.json`、`scenes/complex/scene.json`、`data/manifest.csv`、
`transport/*.py` 本轮**未改动**，继续用你手上那份。

## 2. 快速回归

```bash
cd lmh
python selftest.py
```

期望输出末行：`结果：PASS 142 / FAIL 0`。约 1 秒，不连 MCP、不改远端。

- **A1-5**（你上一轮的证据口径）：临时目录三份变体清单（删 `availability` 列 / 清空该列 /
  删 `scene` 列），`MANIFEST_PATH` 指过去加载 `simple_near_001` → 必须全部报错。
- **A1-6**：正常清单五条 case 仍全部可解析（防误伤）。
- **A1-7**（本轮新增）：临时清单追加一行重复 `case_id` → `_load_scene` / `reset` 均报"重复"。
- **A1-8**（本轮新增）：对 `interfaces/tools.json` 与 `tools.zh.json` 做真实 `json.load`，
  并检查顶层键数与文本字段 —— 你报的未转义引号就是这条能挡住的问题。

全部临时文件都在 `tempfile.mkdtemp()` 里，**不碰你的 `data/manifest.csv`**。

## 3. 签名速查

```python
reset(case_id, render=True, run_id=None, filename=None, output_dir=None,
      allow_restore_pose=False)
step(action, base_id="default", skip_validate=False, run_id=None,
     filename=None, output_dir=None)
preview(base_id, action, target=None, skip_validate=False, run_id=None,
        filename=None, output_dir=None)
validate(base_id, action, scene=None, current_pose=None)      # 签名未变
RunLogger(run_id=None, base_dir=None, case_id=None, scene=None)
run_temp_script(..., allowed_dir=None, case_id=None, scene=None)  # 默认关闭
```

返回字段：

- `reset`：`frame`(真实路径) / `frame_name` / `pose` / `case_id` / `run_id` /
  `scene` / `scene_source` / `scene_loaded` / `pose_source`
- `step`：`frame` / `frame_name` / `pose` / `case_id` / `run_id`
- `preview`：`frame` / `frame_name` / `pose` / `score` / `note` / `case_id` / `run_id`；
  被拒时 `ok:false` + `reason` + `case_id` / `run_id`
- `RunLogger.finish()`：`dir` / `trajectory` / `steps` / `run_id` / `case_id` / `scene`

## 4. 行为变化（HK 集成时请核对）

1. **manifest 表头必须先齐四列**：`case_id` / `scene` / `scene_config` / `availability`。
   缺任一列 → `ToolError`（不再把缺列当空值放行）。
2. **`availability` 必须严格等于 `available`**，空值同样拒绝。
2b. **重复 `case_id` 直接报错**（v3.2 起），不再后行覆盖前行。
2c. **`max_actions` 只收 `int`**（v3.2 起）：`2.0` 判 `invalid`，不再当 2 用。
3. **场景解析不再猜前缀**。正式用例只认 `manifest.csv` 的 `scene_config`；
   临时场景名只认同名目录 `scenes/<id>/scene.json`。旧的 13 列 manifest 会明确报缺列。
4. **`reset()` 未知 case 默认报错**。要退回旧存档位姿必须显式传
   `allow_restore_pose=True`，返回值会如实标 `pose_source="restore_pose"`。
   注意：这**不是**绕过碰撞校验的通道 —— 后续 `validate` 仍会因为没有场景配置返回 `ok:false`。
5. **`step()` 必须传 `base_id`**。默认值 `"default"` 没有场景配置，validate 会以
   "场景配置缺失"拒绝，不再静默跳过碰撞校验。
6. **`run_temp_script` 默认关闭**。需要时设 `LMH_ENABLE_SCRIPTED=1`。
7. **`render_image` 不返回 path 时报错**（以前 `frame=None`）。
8. **`filename` 只接受文件名**，带 `/` 或 `\` 会被拒；目录请走 `output_dir`。

纯增字段（不影响旧读取）：`frame_name`、`case_id`、`run_id`、`scene`、`scene_source`；
日志每条多 `run_id`，有上下文时多 `case_id` / `scene`。

## 5. 限制与口径（不要当成能力）

- `run_temp_script` **不是安全沙箱**：只约束写目录（`allowed_dir`），脚本仍可读任意文件、
  发网络请求、调 MCP。
- 超时是**事后判定**，不能中断死循环；按约定本轮不做硬超时。
- `complex` 场景只有 1 个障碍代理（`collision_proxy=true`），**不宣称完整避碰**。
- 没有逐图机位数据：`simple` / `complex` 的 `scene.json` 都只有统一 `start_pose`，
  不拿别的场景数据填补。
- `score` 在调用方本机执行，不是远程 RPC；远程 `frame` 需先下载到本地再评分。
- **远程验收**：`hk_<run_id>` 这类旧存档别名没有权威场景配置，新版会拒绝。恢复远程验收时
  请提供 HK 测试场景真实的 `bounds` / `obstacles` 映射（`scenes/<id>/scene.json` 或
  manifest 指向的配置），**不借用别的场景代理**。
- 旧 D4 日志按字节保留，本版不改写、不追加进旧日志；本版证据是 `selftest_report.txt`。
- 远程图片跨进程续号、`scripted` 启用、`complex` 完整避碰这三项按你的说明**不再扩展**：
  续号由 HK 用唯一 `run_id` + 显式唯一 `filename` 解决，`scripted` 保持关闭，`complex` 保留单障碍代理。

## 6. 版本与哈希

逐文件 SHA-256 见 `versions.csv`（含 `v3_2_sha256` 对照列）。关键三项：

```
agent_tools.py           a91ad7e9158bcbf26433becda7a80d12ffc13c18bc1eccd105e33f8b44802117
interfaces/tools.json    1b369e7fa20af5f24fb3e6e5f5adb8d2101fe1ca563ab7a239011711c009a092
interfaces/tools.zh.json 14b0623dc2adf7172b2e48eca545a7f88b1c5eee7a6c60e71b0874a3f73a8d05
```

相对 v3.2：`agent_tools.py` +186 / -22 行（goal_to_actions 重写 + 帮助函数与常量）、
两份 Schema 各新增 `center_tol/size_tol_rel/size_tol_abs/step_policy` 四参数与
`_tolerance`/`_step_policy` 两段约定、`selftest.py` +134 / -5 行、断言 106 → 142 条。
逐条见 `CHANGELOG.md`。

## 7. 需要你回什么

只需要回归结果（`PASS 142 / FAIL 0` 或差异条号）。其余接口维持冻结；G 组对照数据回来后一起定增益是否调整。
