# 智能摄影Agent

双击根目录的 **[启动摄影.cmd](启动摄影.cmd)**，输入1、2或3打开对应网页。按回车取消。第一次使用建议先看历史页的“三方对照”。

|选项|如何使用|需要准备|
|---|---|---|
|1　历史实验|六组真实记录、逐轮浏览、三方对照。可直接打开 [history/index.html](history/index.html)|全套图片已随Git提供，浏览器即可，断网可看|
|2　本地实时|使用Semantic-Lite，选择汽车或白陶、摄影任务及目标图。点击“开始摄影”才会渲染和计费|Python 3.13、requirements-demo.txt、本地Blender、场景包、Qwen4-Max权限|
|3　远程实时|确认REMOTE后打开原Gradio网页，默认Mock，手动选择Live|原HK专用场景，Basic。需配置工作站、SSH、SFTP、模型及相关依赖|

[D7下载页](https://github.com/Kai5675/intelligent-photography/releases/tag/semantic-lite-d7) · [完整离线网页](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/history-full.zip) [Waterspeed A→B纯运镜视频](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/Waterspeed-AB-orbit.mp4) · [本地场景包](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/local-scenes.zip)

**下载不要重复。** 已克隆本分支只需将local-scenes.zip解压到仓库根目录。只看历史可单独下载history-full.zip，解压后打开history/index.html。两个包都不含密钥。旧waterspeed-images.zip已不需要。缺少本地场景不影响历史展示和原远程链路。

[团队交接与实验结论](docs/team-handoff.md) · [本地安装、资产校验与任务](docs/semantic-lite.md) · [原Basic网页及远程配置](docs/team-setup.md)

## 统一入口（Windows）

```powershell
.\启动摄影.cmd
.\启动摄影.cmd -Mode history
.\启动摄影.cmd -Mode local
.\启动摄影.cmd -Mode remote
```

指定模式时追加 `-CheckOnly` 只做离线检查。网页端口统一见configs/web.json。本地不启动SSH，远程公网端口只在个人SSH配置的workstation中维护。端口尚未确认时请勿启动远程模式。本分支LMH版本为3.3r2+orbit.1，远程Semantic-Lite和orbit尚未验收，入口禁用。

## Live统一启动与关闭（Windows）

先按配置指南完成虚拟环境、模型环境变量、workstation配置、可信HostKeyAlias和项目外密码文件。随后在项目根目录运行下方命令。旧启动Live演示.cmd仅作兼容包装。

```powershell
.\启动摄影.cmd -Mode remote
```

入口优先使用`.venv-demo`，否则使用`.venv`。不自动安装依赖、创建凭据或新增.env；沿用环境变量，缺少模型密钥且已有.env时才调用原加载脚本。服务器连接参数只读取`ssh -G workstation`。

自动检查资源、HK实例归属、工程路径、源码哈希及本地端口；优先复用符合要求的A/B/C/D。缺少A时调用原启动脚本，不替换不明实例。桥就绪后实际读取场景和相机位姿；网页就绪后自动打开浏览器，仍默认Mock。**启动不调用API、不修改相机、不渲染，也不自动开始摄影任务。**

**人工操作仍有：**新建B隧道会打开窗口输入一次SSH密码，需新建A时再输入一次；保留这些窗口。预检查和图片下载使用现有密码文件自动认证，C/D后台运行。若缺少A但旧B/C占用端口，原脚本门禁仍会拒绝，需先核实并关闭自己的旧窗口。网页中手动选择Live和目标：A使用API上限1、0动作；D使用API上限5、最多4动作。启动授权仍是5次API、4动作、4轮。

主控窗口保持打开。先在网页停止任务并等待结束，再在主控按Ctrl+C；或在另一个终端运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/stop-live-demo.ps1'
```

停止请求禁止新任务，等待在途操作及SFTP释放后按D→C→B关闭本次创建的本地进程；既有服务、A窗口和远程Blender保留。不要直接点主控窗口关闭按钮，它不能保证清理。出现`STOP_DEFERRED`时，依赖服务会保留：确认网页任务结束后再次请求停止；进程归属或相机状态不明时交由人工检查，不盲目强杀或自动恢复相机。

日志在`reports/live-demo/live-<编号>/`：包含所有权记录、只读检查结果、生命周期和C/D日志；新A日志也写入这里。B的交互错误显示在其窗口，不记录密码交互。默认网页端口7860；被其他应用占用时尝试7861～7869并打印实际URL，不结束占用进程。

预检查门槛为CPU≤85%、可用内存≥2GiB、每张可见GPU空闲显存≥1GiB；只是保守门槛，不能保证后续渲染资源。无法确认资源时停止，不自动改渲染方案。端口变化时先安全关闭本次服务，修改个人SSH config的Port后重启。原A/B/C/D手动方式继续保留；现有记录已验证服务复用及网页D任务，远端A首次自动创建等分支不据此宣称通过。

## Mock快速启动（Windows PowerShell）

要求Windows 10/11、64位Python 3.13和Git。当前验证环境是Python 3.13.0；其他Python版本尚未验收。无需服务器、API Key、SSH密码或本地Blender。

公开仓库：[Kai5675/intelligent-photography](https://github.com/Kai5675/intelligent-photography)。一键启动功能位于`semantic-lite`分支，以下命令直接获取该分支。没有服务器权限也能独立使用Mock。

```powershell
$RepositoryUrl = 'https://github.com/Kai5675/intelligent-photography.git'
git clone --branch semantic-lite --single-branch $RepositoryUrl intelligent-photography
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
| lmh/ | v3.3r2+orbit.1、Schema、必要场景/固定数据、版本清单 |
| scripts/ | 原有启动/审查脚本、必要回归工具、环境加载与发布审查 |
| tests/ | 离线回归，包括模拟HTTP/SSH依赖的Live代码路径 |
| test-results/ | 发布仅保留明确白名单内的固定图和小型测试夹具；新任务输出默认不入Git |
| docs/team-setup.md | 队友配置、Live操作与故障处理 |
| requirements-*.txt、constraints.txt | 分层依赖及已验收环境的精确版本约束 |
| .env.example | Live模型配置模板；真实.env不提交，统一启动可调用原脚本读取已有文件 |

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
- LMH默认dolly最大步长0.5，不承诺远景推进更快；网页D任务已通过，其他任务的精度与效率仍需分别验证。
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

本次交付分支`semantic-lite`以原Basic分支的`48fcd3c`为基准，独立发布，不合并main。已经克隆main的队友可执行：

```powershell
git fetch origin refs/heads/semantic-lite:refs/remotes/origin/semantic-lite
git switch --track origin/semantic-lite
```

切换前先保存自己的改动，不使用强制切换。安装依赖及本机凭据后，按上文启动。新电脑只要求安装Python3.13和OpenSSH客户端，不要求创建原开发者的磁盘目录。干净目录验证使用已验收的依赖环境，不等同于在全新系统重新安装依赖成功。公开仓库未自行添加开源许可证，代码和素材的进一步分发遵循团队约定。

```powershell
# 审查Git有效文件清单、内容/归档及可用的本地Git历史；不提交、不推送
& '.venv/Scripts/python.exe' -B -X utf8 scripts/prepare-release.py --manifest reports/publication-manifest.json
# 可选：导出到一个不存在的新目录，验证只依赖正式发布内容
& '.venv/Scripts/python.exe' -B -X utf8 scripts/prepare-release.py --output "$env:TEMP/photography-clean-copy"
```

发现疑似凭据、已跟踪的白名单外文件或历史凭据时阻止导出，须人工处理；脚本不重写Git历史、不自动删文件。自动扫描不能保证发现所有形式的敏感信息，推送前仍需复核清单。历史展示仅发布精选图片和脱敏数据，真实请求、私人配置和运行日志留在本机。
