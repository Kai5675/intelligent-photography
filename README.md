# 智能摄影Agent

面向虚拟场景的Basic摄影Demo：比较当前图片和目标图片，分析同一主体的位置与大小，生成摄影动作，执行后读取新图，再决定继续调整或停止。可独立运行，不依赖Codex。

**当前版本：LMH v3.3r2。**已完成真实VLM＋Blender的CLI闭环、自动SFTP下载、Gradio Mock/Live集成；Live网页仅完成离线集成验收，7.2B/7.3B真实联合实验尚待确认。集成基线为HK200项测试；发布整理后HK204项通过，LMH146项自测通过。Scripted暂缓。

**优先阅读：[队友配置指南](docs/team-setup.md)**，包含从零启动Mock、API/SSH/SFTP配置和真实摄影启动顺序。

## Mock快速启动（Windows PowerShell）

要求Windows 10/11、64位Python 3.13和Git。当前验证环境是Python 3.13.0；其他Python版本尚未验收。无需服务器、API Key、SSH密码或本地Blender。

公开仓库：[Kai5675/intelligent-photography](https://github.com/Kai5675/intelligent-photography)。以下为团队使用的正式仓库地址；本轮完整新环境复现暂缓，不将其描述为已经验收。

```powershell
$RepositoryUrl = 'https://github.com/Kai5675/intelligent-photography.git'
git clone $RepositoryUrl intelligent-photography
Set-Location intelligent-photography
python --version  # 须为3.13；否则先选择自己电脑上的Python3.13
python -m venv .venv
& '.venv/Scripts/python.exe' -m pip install -c constraints.txt -r requirements-demo.txt
& '.venv/Scripts/python.exe' -B -X utf8 -m hk_agent.demo
```

打开http://127.0.0.1:7860，保持终端运行，选择“水平构图调整”并开始摄影。也可以选择相同构图、联合调整及异常案例。端口占用时增加`--port 7861`，不终止占用进程。

**Mock是本地测量＋历史图片回放，不是真实摄影。**回放帧预先固定，不根据上传目标重新生成；默认固定步长和旧0.05容差，用于保留历史轨迹的真实性。

## 系统架构

```text
浏览器Gradio → 同一HK Agent状态机
                 ├─ Mock：本地构图测量 → 模拟执行器 → 固定历史图
                 └─ Live：商业VLM双图分析 → LMH v3.3r2动作转换/校验
                          → LiveExecutor → 本地9877 HTTP桥
                          → 本地13855 SSH转发 → 远端127.0.0.1:13854 Blender
                          ← 新渲染 → 持久SFTP下载 → 校验/本地score/下一轮
```

SSH公网端口来自个人电脑`workstation`别名，与上述内部端口不同；端口变更只修改个人SSH配置并重建已有连接。Mock与Live共享Agent，不维护两套摄影状态机。

## 主要目录

| 目录/文件 | 用途 |
|---|---|
| hk_agent/ | Agent、模型/执行适配、SFTP、CLI与Gradio入口 |
| configs/ | Mock/Live任务、HK场景映射及SSH配置示例 |
| lmh/ | 正式v3.3r2、Schema、必要场景/固定数据、版本清单；原源码不改 |
| scripts/ | 原有启动/审查脚本、必要回归工具、环境加载与发布审查 |
| tests/ | 离线回归，包括模拟HTTP/SSH依赖的Live代码路径 |
| test-results/ | 发布仅保留明确白名单内的固定图和小型测试夹具；新任务输出默认不入Git |
| docs/team-setup.md | 队友配置、Live操作与故障处理 |
| requirements-*.txt、constraints.txt | 分层依赖及已验收环境的精确版本约束 |
| .env.example | Live模型配置模板；真实.env不提交且不会自动加载 |

完整开发历史、旧实验、外部参考、模型/点云、虚拟环境和缓存保留在原电脑，由发布白名单排除。必要的v3.2/v3.3压缩归档和D4参考因回归校验保留；不是当前运行入口。详情见[LMH索引](lmh/README.md)。

## Live真实运行

Live需要已有服务器与模型权限，复现的是已验收的HK彩色几何体场景。任意新服务器/新场景尚不支持一键部署；不得借用不匹配的场景边界。

1. 安装附加依赖：`& '.venv/Scripts/python.exe' -m pip install -c constraints.txt -r requirements-sftp.txt`。
2. 按[配置指南](docs/team-setup.md)填写本机SSH别名、经独立确认的HostKeyAlias可信密钥和项目外密码文件。
3. 复制`.env.example`到`.env`，填写自己的模型密钥，再运行`& './scripts/load-env.ps1'`，只加载到当前终端。
4. 由任务负责人确认HK实例、场景与资源；沿用A/B/C终端，优先复用已有实例。服务可用性须由实际场景/位姿读回确认。
5. 获得本次任务预算授权后启动：

```powershell
& '.venv/Scripts/python.exe' -B -X utf8 -m hk_agent.demo --allow-api --allow-remote --allow-live-vlm --api-budget 5 --live-action-cap 4 --max-iterations 4
```

启动仍默认Mock。选择Live，再选择预设目标或上传同场景、同一个red_cube的512×512目标图，点击开始才消耗真实资源。主体不可靠、配置不匹配或权限不足时停止，不编造观测。上传的红色主体检查不是通用场景识别器，目标来源仍需用户确认。

Live初始图来自真实reset/渲染/下载；每轮使用新图分析。正式策略使用0.02位置容差、max(0.01,0.08×目标高度)大小容差和自适应步长，未开放未经标定的系数。任务内复用SFTP连接，结束关闭。原CLI仍默认SCP，可显式`--transfer sftp`。

停止是协作式请求，不能撤回在途API/动作/渲染；禁止后续提交，等待确认状态。“重置界面”只清理本地展示；Live开始时明确复位，正常结束保留最终机位。下载失败不重放动作；旧图和旧评分失效，位姿未知时安全停止。同一电脑Demo互斥，但多人跨电脑仍须协调，不能并发操作共享相机。

## 当前能力与限制

- Basic支持主体位置和大小调整，具有预算、逐轮解释、错误处理、历史最优、结果JSON和图片留档。
- 像素相似度只是辅助指标，不是摄影美学评分；进入控制容差不等于严格摄影质量达标。
- 当前主要支持已验收HK场景与红色立方体；Truck、通用主体检测、复杂场景和Scripted均未开放。
- LMH默认dolly最大步长0.5，不承诺远景推进更快；v3.3r2默认策略的真实收敛效果仍待联合实验。
- 商业账户、网络和共享服务器资源可能不可用。程序不自动更换服务商，不配置免密SSH，也不建立后台守护进程。

## CLI与离线测试

```powershell
# 无远程、无API的CLI
& '.venv/Scripts/python.exe' -B -X utf8 -m hk_agent --mode mock
# 完整测试需SFTP可选依赖；所有外部连接均由测试替身替代
& '.venv/Scripts/python.exe' -m pip install -c constraints.txt -r requirements-sftp.txt
& '.venv/Scripts/python.exe' -B -X utf8 -m unittest discover -s tests
# LMH自测，必须从lmh目录运行
Push-Location lmh
& '../.venv/Scripts/python.exe' -B -X utf8 selftest.py
Pop-Location
```

核心CLI不导入Gradio；不需要网页时可只安装`requirements-core.txt`（及需要的SFTP依赖）。扩展任务应更新配置和真实场景映射，先用模拟依赖验证状态与安全边界，不修改LMH原算法。新增发布文件须同步`.gitignore`白名单；不可通过删除有效断言或伪造历史图片适配新动作。旧版本实验驱动保留用于离线回归，不应直接用于当前新版真实摄影。

## 发布与协作

2026年12月10日：发布白名单已整理并审查，干净源副本的Mock浏览器操作已验证；新虚拟环境依赖安装成功，进一步完整复现按负责人要求暂缓。GitHub克隆与Live实机复验未开展；仓库地址已确认，正式上传单独执行。

目标为公开仓库[ Kai5675/intelligent-photography ](https://github.com/Kai5675/intelligent-photography)，分支main。首次提交仅包含经过白名单与敏感信息检查的工程文件。不自行添加开源许可证，公开前须确认协作者代码和素材的共享许可。

```powershell
# 审查Git有效文件清单、内容/归档及可用的本地Git历史；不提交、不推送
& '.venv/Scripts/python.exe' -B -X utf8 scripts/prepare-release.py --manifest reports/publication-manifest.json
# 可选：导出到一个不存在的新目录，验证只依赖正式发布内容
& '.venv/Scripts/python.exe' -B -X utf8 scripts/prepare-release.py --output "$env:TEMP/photography-clean-copy"
```

发现疑似凭据、已跟踪的白名单外文件或历史凭据时阻止导出，须人工处理；脚本不重写Git历史、不自动删文件。自动扫描不能保证发现所有形式的敏感信息，推送前仍需复核清单。新渲染和含个人路径的历史记录只在确有离线回归依赖时保留，均不代表本轮新摄影成果。
