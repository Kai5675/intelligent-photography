# CHANGELOG

## v3.3r2（2026-12-09，HK 验收反馈修复）

依据 HK《定稿符合情况与待LMH处理》（V33-1/2/3）。只动 `goal_to_actions` 的 dolly
除法通路与文档口径，其余接口维持 v3.3 冻结。

### V33-1 非有限中间结果 → invalid（代码修复）

- dolly 死拍式 `S·|dh|/(c·ch²)` 除法前后各加一道检查：
  - 分母 `c·ch²` 下溢为 0（HK 复现：`dolly_c=5e-324`）→ 显式 invalid；
    修复前裸除法抛 ZeroDivisionError，explain=True 也崩。
  - 中间结果非有限（HK 复现：`dolly_c=1e-320`，分母落最小非规格化数，
    0.9·0.28/5e-324 ≈ 5e322 溢出 inf）→ 显式 invalid；修复前被 `_clamp_round`
    截成 dolly_max 返回 ok，把无意义步长当正常输出。
  - 落实定稿约定"非有限中间结果 invalid"；非 explain 模式抛 ToolError
    而非 ZeroDivisionError。
- pan/tilt **不加**同款检查：无除法，|dx|、|dy| ≤ 1 且增益有限，乘积不可能超过
  float 上限——加了也无法被自测覆盖，不写死代码。
- 默认参数不触发（HK 已注明）；极端系数属于显式传参错误，按约定转 invalid 而非崩溃。

### V33-2 ch_min 口径（LMH 裁定：允许下调）

- `step_policy.ch_min` 允许低于默认 0.02，参数校验层不拦（正有限数即可），
  下调后小主体 dolly 放行（selftest G-j 用例）。
- 死拍式拟合数据（HK 任务 E 十步）不含 ch<0.02 区间，下调后的精度风险由调用方承担。
- 与 HK 最小边界一致：适配层仍只开放 mode/dolly_max，其余系数按定稿默认值使用。

### V33-3 交接口径（确认，无代码改动）

- `mode="fixed"` 只复现步长；完整 v3.2 行为需配旧容差
  （`center_tol=0.05, size_tol_abs=0.05, size_tol_rel=0`）。
- `step_policy` 必须是对象，不加字符串兼容。

### 自测：PASS 146 / FAIL 0（142 → 146，新增 G-j 段 4 条）

## v3.3（2026-12-03 定稿，12-09 HK 确认）— 分项容差 + 自适应步长

设计过程：《goal_to_actions优化提案_20261203.md》§6（v3，含 HK 两轮复核修正）。
改动全部集中在 `goal_to_actions` 与两份 Schema，其余接口维持冻结。

### 分项容差（HK 12-03 定稿 0.02 / 0.08 / 0.01，12-09 确认）

- 新可选参数 `center_tol`（默认 0.02，绝对）、`size_tol_rel`（0.08，相对目标占比）、
  `size_tol_abs`（0.01，下限兜底）；大小判定 `|dh| <= max(0.01, 0.08*th)`，小主体自动收紧。
- 根因：旧单一 0.05 绝对死区对 th≈0.28 等于约 18% 相对误差——HK 真实闭环实测的现象。
- v3.2 复现：`center_tol=0.05, size_tol_abs=0.05, size_tol_rel=0`（G1/G3 对照组）。
- 参数校验：有限数值、[0, 上界) 内、拒 bool/str/NaN/inf。

### 自适应步长（HK 12-03 定稿参数，12-09 确认）

- pan/tilt 常数增益 45°/42° 每占比；dolly 死拍式 `S·|dh|/(c·ch²)`，c=0.35（响应 ∝ ch²，
  HK 任务 E 十步拟合）、S=0.9。
- 输出 `round(clamp(prop, min, max), 3)`，**舍入后再查一次上下界**（HK 12-09 补充：
  上限 0.5006 舍入成 0.501 要防止越界——selftest G-e 用例），舍入不归零；
  min ≤ max 校验期强制。
- `dolly_max` 默认 0.5（末端细调 + 容差修复，不承诺加快远景推进——HK 回放 E 十个状态
  全部饱和）；1.0/1.5/2.0 为待批准的显式实验参数（12-09 确认）。
- `ch < CH_MIN=0.02` 且需要 dolly → 整次显式 invalid（12-09 确认）；不需 dolly 不误拦 pan/tilt。
- **cap-to-error 删除**（HK 复核：自适应公式下比例步恒小于 cap，数学空洞）；
  防过冲由 S<1 + 状态相关增益 + 容差停机承担，限幅降低风险不保证无过冲（12-09 修正表述）。
- `mode="fixed"` 复现 v3.2 步长，供 G1/G3 对照组。

### 文档与 Schema

- 两份 Schema 新增 `_tolerance` / `_分项容差` 与 `_step_policy` / `_步长策略` 约定段，
  `goal_to_actions` 增四参数说明，样例 pan 值 5.0 → 3.6（自适应）；写完立即 `json.load` 自检（A1-8 保留）。
- `docs/接口问题回复.md` 新增 §11；`README` 重写第 0 节。

### 自测：PASS 142 / FAIL 0（106 → 142，新增 36 条）

clamp 三段（饱和/下限/中段）、舍入护栏 0.5006、min≤max、ch 边界三态（<0.02 需 dolly 拒 /
不需 dolly 不拦 / 恰 0.02 不拒）、step_policy 八种非法值 + 非对象、容差非法值四种、
fixed 复现 v3.2、E 回放（ch=0.207, dh=0.1465 → 死拍 8.788 截 0.5）、
近→远（ch=0.541, dh=-0.041 → -0.36）、th=0.5 双向边界。

---

## v3.2（2026-12-02 深夜）— 修 HK 集成反馈的三个小问题

你说了三个，都是我在 v3.1 里的疏漏，逐条修：

### 1. `interfaces/tools.json` 第 6 行 JSON 无法解析（我上一轮改坏的）

- **原因**：上一轮我在 `_scene_mapping` 里写了 `availability must equal "available" exactly`，
  内层双引号没转义，整份英文 JSON 直接语法错误。中文 Schema 那段没用引号，所以正常。
  这是我的失误——上一轮我改完只 `json.load` 了两份文件却漏看其中一份的报错，没有把
  "Schema 能否解析"做成固定断言，所以你那边才在集成时踩到。
- **修法**：改为 `\"available\"`；两份 Schema 的 `_scene_mapping` / `_场景映射` 同时补上
  重复 `case_id` 的口径。
- **防回归**：新增 **A1-8**，对两份 Schema 真做 `json.load` 并检查顶层键数与文本字段。
  以后谁再写坏 JSON，`selftest.py` 会直接红，不用等集成。

### 2. 重复 `case_id` 后行覆盖前行

- **修法**：`_case_scene_map` 建映射时检测到重复 `case_id` 立即 `ToolError`，报出重复的 id
  和 manifest 路径。理由和你一致：后行覆盖等于悄悄换了场景配置，还不报错。
- **自测**：**A1-7** 在临时清单末尾追加一行重复行（故意改成指向 complex），
  `_load_scene` 与 `reset` 都必须报"重复"。

### 3. `max_actions` 仍接受 `2.0`

- **修法**：只接受 `int`（`bool` 排除），`float` 一律 `invalid` —— `2.0` 值虽等于 2，
  但类型不是 int，按你的 int-only 口径显式拒绝；不再 `int()` 截断。
- **自测**：原"2.0 按 2 收"的用例改成"2.0 → invalid"，`2` 仍正常。
- Schema 里 `max_actions` 的说明同步改成 int-only，并点明 `2.0 != 2`。

### 本轮结果

- `python selftest.py` → **PASS 106 / FAIL 0**（v3.1 为 100 条，新增 6 条）。
- 复现链：你 11-30 的 `lmh.zip` → r2 补丁 → 覆盖 v3.2 五个文件 → 106/0；
  解包 zip 逐文件哈希与 `versions.csv` 全一致。

### 按你的说明冻结、不扩展

- 远程图片跨进程续号：HK 用唯一 `run_id` + 显式唯一 `filename` 解决，工具侧不加机制。
- `scripted` 保持禁用，不开发安全沙箱与硬超时。
- `complex` 保留单障碍代理，不扩展完整避碰。

---

## v3.1（2026-12-02 深夜）— 修 HK 复核指出的两处 availability 缺口

你复核 v3 后指出第 5 条落地不完整，两点都成立，本轮只改这两处（其余行为与 v3 完全一致）：

### 1. `_case_scene_map` 不校验 CSV 表头
- **旧**：直接 `csv.DictReader` 迭代。缺 `availability` / `scene` 列时 `row.get(列)` 得到
  `None`，逐行 `.strip()` 成 `""`，映射照常建出来 —— 等于把"不可判定"当成"可执行"。
- **现在**：先取 `reader.fieldnames`，校验
  `MANIFEST_REQUIRED_COLUMNS = (case_id, scene, scene_config, availability)`；
  缺任一列直接 `ToolError`，报错文本里列出缺的列名。表头为空也报错。
- 为什么 `scene` 也算必需：日志/返回值要带场景名，缺了无法定位是哪套边界；不是可选装饰。

### 2. `_resolve_scene` 的 availability 条件过宽
- **旧**：`if availability and availability != "available": raise` —— 空值/缺列时条件为假，
  直接放行。
- **现在**：`if availability != "available": raise` —— 空值、`missing_legacy_placeholder`、
  大小写不一致等一律拒绝。报错里带实际取到的值（`availability=''`）。
- 顺带删掉 `if isinstance(entry, str)` 的旧口径兼容分支：`_case_scene_map` 是唯一生产者，
  它现在总返回完整 dict，留着这分支只会让"半张映射"悄悄过关。

### 3. 自测
- 新增 **A1-5**（复现你的证据口径）：只在系统临时目录造三份变体清单 ——
  删 `availability` 列、清空该列、删 `scene` 列；把 `MANIFEST_PATH` 指过去加载
  `simple_near_001`。改前三份都能加载 simple，改后三份全部报错。
  另加两条：`reset` 同样拒绝、`validate` 返回 `ok:false`（不抛裸异常）。
- 新增 **A1-6**：正常清单五条 case 仍全部可解析，确认没误伤。
- 结果：`PASS 100 / FAIL 0`（v3 为 90 条）。
- 全程不写 `data/manifest.csv`，临时文件在 `tempfile.mkdtemp()` 里。

### 4. 按你的说明记录、不改代码的边界
- 旧 D4 日志按字节保留，不补写、不改写成新版验收证据；本版证据只有 `selftest_report.txt`。
- `hk_<run_id>` 存档别名没有权威场景配置，新版会拒绝；即使 `allow_restore_pose=True` 复位成功，
  后续 `validate` 仍返回 `ok:false`。远程验收需 HK 提供真实 `bounds` / `obstacles`，
  不借用别的场景代理。
- 重复 `case_id` 仍是后者覆盖前者，本轮未改；需要报错请回一句。

---

# v3（2026-12-02）

基线 = 你 11-30 的 `lmh.zip` + r2 补丁（你已确认可正常应用、原则上采纳）。
本版在其上补齐剩余 7 条约定，并改为完整文件交付。

## 逐条对照

### 1. 构图输入：有限数值、0~1、中心恰 2 个、拒字符串/布尔；死区 0.05 + 1e-9
- r2 已实现：`_strict_number` / `_strict_ratio` / `_strict_center`；
  `abs(diff) > 0.05 + FLOAT_EPS`（`FLOAT_EPS = 1e-9`）。
- 本版无代码改动，只补自测：NaN / inf / 1.5 / -0.2 / `"0.62"` / `True` / 3 元素 /
  高度为字符串或 inf 共 9 类输入全部 `invalid`；`0.55-0.50` 判 `satisfied`，`0.56` 仍动作。

### 2. `max_actions` 必须正整数，非法返回 invalid
- r2 已去掉 `int()` 截断：bool、字符串、非整数 float、inf/nan 一律 `invalid`，`<=0` 也 `invalid`。
- 本版把这句话在 Schema 里写死为"正整数（>=1）"，自测补 0 与 -3 两条。
- 默认 list 模式仍抛 `ToolError`（空列表会被误读成"已到位"），`explain=True` 时返回
  `status="invalid"`；两种模式的取舍在 `tools.json` / `tools.zh.json` 里写明。

### 3. 单位方案 A；stop 只作外层终止
- r2 已实现：`validate` 与 `apply_action` 都要求显式 `unit`，且必须与动作匹配；
  stop 在 `validate` 返回 `ok:false`，在 `step` 抛 `ToolError`，在 `preview` 返回 `ok:false`。
- 本版无行为改动。

### 4. 序号从 1、reset 纳入 run_id 命名；三者统一支持 filename/output_dir；用返回路径
本版新增：
- `_render_frame(kind, run_id, case_id, filename, output_dir)`：`reset` / `step` / `preview`
  统一走它。
  - 自动名：`<run_id>_reset_<case_id>_0001.png`、`<run_id>_step_0001.png`、
    `<run_id>_preview_0001.png`，序号从 1，reset 也计数。
  - `filename` 只接受文件名（带 `/` 或 `\` 拒绝），`output_dir` 原样透传给 `render_image`。
  - **返回 `render_image` 报告的真实路径**；没有 path 直接抛错，不再返回 `None`。
- `_max_index_in_dir`：`output_dir` 若是本机可读目录，生成名字前先扫
  `<prefix>_NNNN.png` 的最大序号再续号，避免同一 `run_id` 重开进程时覆盖上一轮图片。
- 返回值新增 `frame_name`，方便你核对实际落盘名。

### 5. case_id / run_id 严格区分；日志补 case_id + scene；manifest 的 scene_config 权威
本版新增（含 3 处破坏性变更，见下）：
- `_case_scene_map()` 改为返回完整行信息 `{scene, scene_config, availability}`，
  `scene_config` 相对 `data/` 解析并限制在包内（`_scene_config_path`）。
- `_resolve_scene()` 重写：
  - manifest 有该 case → **只认 `scene_config`**；缺列/文件不存在/不可读 →
    `ToolError`；`availability` 非 `available`（如 `api_connect_001`）→ `ToolError`。
  - manifest 无该 case → 只认同名目录 `scenes/<case_id>/scene.json`。
  - 都不满足 → `ToolError`。
  - **删除**：目录名前缀猜测、查不到时返回 `{}` 的空配置兜底。
- `validate()`：自动解析场景时，配置缺失/错误 → `ok:false`；配置里缺
  `activity_bounds` 或 `obstacles` → `ok:false`（无碰撞也要显式给空数组）。
  显式传入 `scene` 的自测调用不受此限。
- `reset()`：配置缺失/错误或没有 `start_pose` → 默认 `ToolError`；
  显式 `allow_restore_pose=True` 才退回 `restore_pose`，并标 `pose_source="restore_pose"`。
- `_check_id()`：`case_id` / `run_id` 只允许字母数字与 `._-`，且不以符号开头；
  两者各自校验、互不顶替，同时挡住 `../` 路径穿越。
- `RunLogger(run_id, base_dir, case_id, scene)`：每条 events 都带 `run_id`，有上下文时带
  `case_id` / `scene`；`trajectory.json` 顶层同样带这两个字段；新增 `set_case()` 后挂上下文。
- `run_temp_script` 也接受 `case_id` / `scene` 并写进日志。

### 6. allowed_dir 只做目录约束；不做沙箱/硬超时；scripted 暂不启用
- r2 已把 `allowed_dir` 落实为写入约束（run 目录必须落在其内）。
- 本版新增 `_SCRIPTED_ENABLED`，**默认 False**：调用直接报"暂不启用"；
  设 `LMH_ENABLE_SCRIPTED=1` 可显式打开。`timeout_sec` 仍是事后判定，不做硬超时。
- Schema 里 `run_temp_script.enabled = false`，并写明"basic 闭环不依赖它"。

### 7. 灰色图 / 复杂场景只作数据缺失声明
- 不改数据、不补数据：`simple` / `complex` 两份 `scene.json` 都没有逐图机位字段。
- `complex` 仅 1 个障碍代理、`collision_proxy=true`，文档里不宣称完整避碰。
- 自测里加了两条断言，防止以后有人悄悄塞进"补出来的"逐图机位。

## 破坏性变更（HK 需要改的地方）

1. 旧 13 列 manifest（无 `scene_config`）不再可用 → 补列，否则所有正式 case 报错。
2. 前缀映射（`simple_near_001 → scenes/simple/`）删除 → 必须走 manifest 或精确目录。
3. `reset()` 未知 case 不再静默 `restore_pose` → 显式 `allow_restore_pose=True`。
4. `step()` 不传 `base_id` 会因场景缺失被拒 → 正式调用必须传 case id。
5. `run_temp_script` 默认关闭。
6. `render_image` 无 path 时抛错（以前 `frame=None`）。

## 关于 10 张测试图片

按你的说明：整理前后只是移动目录，文件名与内容哈希均未变，不存在"重新保存"。

我此前用本地留存的同名副本做内容哈希比对，得到"0/10 匹配"，据此推断"重新保存"——
这个推断**撤回**。不同批次产物之间哈希不同，不能推出"重存"；此后不再把这 10 张图
当作接口问题记录。

## 自测

- 命令：`python selftest.py`
- 结果：`PASS 90 / FAIL 0`（本机 Windows，Python 3，纯本地，不连 MCP）
- 覆盖：A1-1~A1-4、A2 四状态、C1、C4/C7 文档断言、第 1~7 条共 90 条。
- 完整输出见 `selftest_report.txt`。
