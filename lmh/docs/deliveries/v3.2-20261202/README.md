# LMH 工具交付包 v3.2（2026-12-02）

本包是**完整文件交付**，不是补丁。以本包为准，不要在 v3 / v3.1 或 r2 补丁上再叠加任何东西。

v3.2 = v3.1 + 你集成反馈的三个小问题。**本轮之后接口冻结**，除联调发现真问题外不再改版本。

## 0. 相对 v3.1 只改了什么

| # | 问题 | v3.1 | v3.2 |
|---|---|---|---|
| 1 | `interfaces/tools.json` 第 6 行 `_scene_mapping` 里 `"available"` 没转义 → 英文 Schema 整体无法解析 | 会 `json.load` 失败 | 改为 `\"available\"`；两份 Schema 都能解析，`selftest` 新增 A1-8 真解析 |
| 2 | manifest 重复 `case_id` | 后一行覆盖前一行 | `_case_scene_map` 检出重复立即 `ToolError`，报重复 id 与文件 |
| 3 | `max_actions` 仍接受 `2.0` | 整数值 float 按 int 收 | 只接受 `int`（排除 `bool`），`2.0` 判 `invalid`，与 HK int-only 一致 |

其余行为、签名、返回字段、场景数据与 v3.1 完全相同。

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

期望输出末行：`结果：PASS 106 / FAIL 0`。约 1 秒，不连 MCP、不改远端。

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

逐文件 SHA-256 见 `versions.csv`（含 `v3_1_sha256` 对照列）。关键三项：

```
agent_tools.py           6af1905ea82b92b7d662c4e4e8cc09a05b7aa50d622d8861fd3970a972f34c83
interfaces/tools.json    3a5f6d019c542fa22b951e4a4cdfd56b6177df057231e8290a8a088818e7f778
interfaces/tools.zh.json 14c10c41f491a2f2b7a6a3c5f9a00bda4b9985605babe05ab1b9e72d3ec1b05d
```

相对 v3.1：`agent_tools.py` +13 / -7 行；两份 Schema 各 +2 / -2 行（转义修复 + `max_actions`
与重复 `case_id` 的措辞）；`selftest.py` +38 / -2 行、断言 100 → 106 条。逐条见 `CHANGELOG.md`。

## 7. 需要你回什么

只需要回归结果（`PASS 106 / FAIL 0` 或差异条号）。回归过了就冻结接口，后续集中联调与 Demo。
