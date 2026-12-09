# LMH交付索引

更新：2026年12月9日。正式工具为**v3.3r2（LMH_tools_v3_3r2_20261209完整包）**，替换v3.3，没有叠加补丁或修改LMH交付源码。当前已完成新版本地集成与离线回归，尚未进行v3.3r2真实摄影效果验收。**不需要更新远端Blender服务、HTTP桥或SSH隧道。**

## 阅读入口与目录

| 位置 | 用途 |
|---|---|
| agent_tools.py、selftest.py | 唯一正式实现及LMH离线自测，当前v3.3r2 |
| interfaces/tools.json、tools.zh.json | 与正式源码配套的两份工具说明 |
| docs/接口问题回复.md | LMH当前回复；§12裁定V33-1/2/3，优先于旧段落 |
| docs/deliveries/v3.3r2-20261209/ | 本包原始README、CHANGELOG、versions.csv、作者selftest_report.txt，保留原字节 |
| docs/deliveries/v3.3-20261203/ | 上一版原始元数据；runtime.zip保存可恢复的5份v3.3运行文件 |
| docs/deliveries/v3.2-20261202/runtime.zip | 可恢复的旧版5份运行文件，供旧实验G1对照 |
| docs/deliveries/其他版本目录 | 历史说明与回执，不是当前运行入口 |
| data/、scenes/ | 原manifest、10张固定图、simple/complex配置，本版未改 |
| transport/ | 原HTTP桥及Blender服务源码，本版未改 |
| runs/ | LMH原始D4及示例记录，不属于HK新版验收 |
| reference/agent_prototype.py | 历史Agent原型，不导入、不运行 |
| goal_to_actions优化提案_20261203.md | 本机设计参考，默认不发布；实现以当前源码为准 |

HK的运行代码、配置及实验记录仍分别位于项目hk_agent/、configs/、test-results/。本次9个文件落到正式位置与元数据目录，移除已核验的重复解压层，不维护第二套可运行源码。旧场景、数据、D4与验收记录没有改写。

- [正式版本清单](docs/deliveries/v3.3r2-20261209/versions.csv)
- [LMH原始说明](docs/deliveries/v3.3r2-20261209/README.md) · [CHANGELOG](docs/deliveries/v3.3r2-20261209/CHANGELOG.md)
- 本机集成证据：`test-results/lmh-v3.3r2-20261209/`（本机保留，默认不随发布；队友可运行selftest与HK回归复核）。
- 本机设计历史：`lmh/docs/HK相机响应数据_20261203.md`、`HK接口问题历史_20261126.md`（默认不随发布）。

## 版本与完整性

5份运行文件的新哈希、当前v3.3旧基线均与新版versions.csv一致，按原字节复制，不做LF/CRLF转换。其余4份元数据也核对原字节后归档。当前agent_tools.py SHA256：

`6fdd901854e9bfd704fc494c672fc99b57edc6c50cc03202b5b627bfd6954a82`

上一版v3.3 SHA256为`a91ad7e9158bcbf26433becda7a80d12ffc13c18bc1eccd105e33f8b44802117`，可在其runtime.zip恢复，不能作为当前哈希。恢复应整组恢复5份文件；v3.3保留其原数值边界缺陷。v3.2归档继续保留，调用时必须显式G1参数，不混用新旧接口。

**包内文档残留（未修改LMH原文件）**：新版README §2和§7仍写PASS 142，§6仍列旧v3.3哈希并称v3_2_sha256列；实际新版清单列名是v3_3_sha256，SHA与实物一致，实际selftest为146/0。以versions.csv、源码和实际执行结果为准。未取得原ZIP，未声称核验压缩包本身的哈希。

## v3.3r2实际变化与已沟通问题

源码比较确认，只有goal_to_actions的dolly除法分支及对应说明改变；所有函数签名、默认增益/容差/步长、环境变量及通信参数均保持v3.3。

| 条号 | 最新状态与HK处理 |
|---|---|
| V33-1 数值边界 | **已修复并复现验证**：分母下溢为0、计算结果为inf/NaN时返回invalid且动作为空；非explain模式抛ToolError，不再裸除零或将inf截成0.5。HK旧的“应崩溃”测试更新为正确拒绝断言。 |
| V33-2 可调项范围 | **已明确**：LMH允许ch_min下调，但ch<0.02没有标定精度保证。HK继续只开放mode/dolly_max，保留默认ch_min=0.02及其他系数，不扩大Demo可调项。 |
| V33-3 fixed口径 | **确认，无改动**：step_policy必须为对象，fixed只恢复固定步长；完整v3.2行为还需旧容差。HK原G1配置无需修改。 |

HK原ArithmeticError安全拒绝保留为异常防线，不再将它作为LMH缺陷仍未修复的依据；没有在HK重复实现dolly公式。API、Agent状态机、SFTP生命周期及失败处理未因本版改变。Demo只同步版本标识。

## 当前控制与接口约定

| 项目 | 正式行为（与v3.3一致） |
|---|---|
| 位置到位 | abs(dx)、abs(dy)≤center_tol＋1e-9，默认0.02 |
| 大小到位 | abs(dh)≤max(size_tol_abs,size_tol_rel×目标高度)＋1e-9，默认0.01/0.08 |
| pan/tilt | 比例步45×abs(dx)、42×abs(dy)，默认1～5度 |
| dolly | 0.9×abs(dh)/(0.35×当前高度²)，默认0.05～0.5场景单位，新增上述有限性拒绝 |
| 边界 | clamp→round(...,3)→重查上下界；默认ch<0.02且需要dolly时invalid |
| 优先级/方向 | pan→dolly→tilt；带符号误差为目标减当前，底层轴约定不变 |
| 预算/解释 | max_actions仅正整数；HK每轮1，explain=True区分ok/satisfied/invalid/unsupported |
| G1旧版回放 | step_policy={"mode":"fixed"}，center_tol=0.05，size_tol_abs=0.05，size_tol_rel=0 |
| G4正式默认 | adaptive＋新分项容差；不开放未标定的系数或ch_min |

reset、validate、preview、step、score、predict、受限运行器状态和传输协议未变。preview仍先下载后本地评分，step失败仍读回真实机位并作废旧图/评分；stop不传step。场景由manifest权威映射，case_id/run_id严格区分，availability必须可用。Scripted仍暂缓，原exec原型不启用。

## HK集成与离线证据

- LMH selftest实际**146/0**；HK全部**200项离线回归通过**，详见本次验收记录。旧有效测试保留，专记旧数值缺陷的断言按修复行为更新，并补溢出、ToolError及ch_min调用边界测试。
- 17条C/D/E/F历史状态的G1～G4输出与上一版v3.3逐项一致，旧终态判定也一致；这是离线输入对照，不是新版真实摄影收敛证据。
- 正式Agent与LMH共享分项停止规则；Mock CLI/Demo继续显式G1历史回放，Live默认G4。VLM Prompt、SFTP源码、场景与通信链路保持不变。
- simple/complex仍缺逐图真实机位，complex仍只有单障碍代理；不能作为完整真实闭环或避碰验收数据。D4按字节保留。
- 启动新本地Agent或重启本地Demo进程后加载新版源码；无需因本包重建远端服务。本轮API/SSH/新渲染均为0，未检查远端在线状态。

目前路线仍是7.2A集成离线已完成，等待7.2B/7.3B联合真实验收确认；预算及操作统一以[项目README](../README.md)为准。
