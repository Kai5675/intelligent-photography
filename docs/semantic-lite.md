# Semantic-Lite本地摄影入口

开发分支 `codex/semantic-lite` 基于 `48fcd3c844943a628a79c3246333c343b637e0e6`。本地入口使用本分支的执行器和配置。原Basic和远程网页继续可用。先看[团队交接](team-handoff.md)了解实验结论。

## 日常运行与离线检查

在当前工作树根目录双击 `启动摄影.cmd`，或用下面的PowerShell命令。三条命令都只检查入口，不会打开浏览器、运行Blender、发送API或启动SSH。去掉 `-CheckOnly` 可使用对应入口。不要将历史实验的 `--check` 当成这里的离线检查，它会启动真实Blender渲染。

```powershell
.\启动摄影.cmd -Mode history -CheckOnly
.\启动摄影.cmd -Mode local -Strategy semantic-lite -Case ab -Task match_view -CheckOnly
.\启动摄影.cmd -Mode remote -Strategy basic -CheckOnly
```

本地策略和摄影任务分开选择。Basic只支持 `composition_only`。Semantic-Lite也支持纯构图，汽车ab及ba默认 `match_view`，白陶vase默认 `keep_view`。这两条汽车路线参考面不同，因此不用于保持观察面。白陶参考只做同面精调，场景未授权环绕。不支持的组合会在启动前拒绝，不自动切换到远程。

本地入口先核对可执行文件、场景与目标哈希、主体绑定和配置，再显示预算。输入LIVE才启动单次真实运行，使用进程中的模型配置，密钥缺失时可从当前工程未跟踪的.env加载。Basic最多5次请求、4个动作、5张图，Semantic-Lite最多6次请求、5个动作、6张图。每次写入独立的 `runs/local/<日期时间>-<案例>-<策略>-<唯一编号>/`，目录会显示在终端。查看run_result.json、captures.json、executions下的PNG及native/result.json。日常运行不占用历史take编号，不自动评估或更新历史网页。

## 从干净克隆准备本地摄影

Windows、Python 3.13、Blender 5.3.1。下载[官方Blender](https://www.blender.org/download/)，按本机情况配置路径。以下操作只在首次安装时执行。已有配置请保留。

```powershell
python -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -c constraints.txt -r requirements-core.txt
if (!(Test-Path configs/blender.local.json)) { Copy-Item configs/blender.example.json configs/blender.local.json }
```

把 `configs/blender.local.json` 的 `executable` 填为自己的blender.exe完整路径，建议用正斜杠。也可临时设置 `HK_BLENDER_EXE`。解析顺序为环境变量、本仓库配置、已指定的HK_LOCAL_PROJECT配置、PATH。菜单可复用同一Git主工作区配置和虚拟环境，优先本仓库的.venv-demo、.venv。后台运行启用factory-startup和disable-autoexec。本地不需要SSH、MCP、Gradio或SFTP。真实计费前按[模型配置](team-setup.md)在本机进程或未跟踪的.env提供DASHSCOPE_API_KEY，仅用可信HTTPS端点，本地策略固定qwen4-max。

### 获取场景和图片

程序不自动下载。向项目资料保管人索取下表中已获许可的包。解压到仓库根目录，保留目录结构，仅补充缺失文件。用 `Get-FileHash 文件名.zip` 比对SHA256。只浏览白陶无需安装任何包。

|包|用途|SHA256|
|---|---|---|
|waterspeed-images.zip|补充history/images中的10张汽车PNG，仅授权成员使用|18680a6ac1a8e9c27ab4b76acdb444062066e74d4470e0481d99cdc98654b496|
|local-scenes.zip|仅供获准的团队成员本机使用。含下面两份场景，不含目标机位文件|e0101b2ed463229dc56a9a8fb1677f3011dfdda4a9621808e78de888e3b35f82|

- 汽车用 `assets/local/waterspeed/scene.blend`。也可从[队友的固定版本归档](https://github.com/Kai5675/intelligent-photography/blob/7572a3f8f611240d48d4fea616bb24195373ffdb/docs/assets/coach-original.zip)中仅取 `samples/waterspeed/Waterspeed_camera_demo.blend` 改名放入。汽车还需图片包。归档A/B预览图与实验参考PNG哈希不同，不能代替。未发现对外再分发许可，汽车场景和渲染图不入公开Git。
- 白陶用 `assets/local/window_vase/scene.blend`。本项目自搭摄影棚使用Poly Haven的[Ceramic Vase 02](https://polyhaven.com/a/ceramic_vase_02)和[Wood Table 001](https://polyhaven.com/a/wood_table_001)，2K，按[官方CC0许可](https://polyhaven.com/license)使用。原始模型和材质不含灯光、相机和场景配置，复现实验须使用已打包的场景。可单独向项目方索取这个文件。白陶目标图已在Git中。
- 可将环境变量 `HK_PHOTO_ASSETS` 设为包含上述两个场景目录的绝对路径。优先使用该资产根目录下 `ab/target.png`、`ba/target.png` 或 `vase/target.png` 的历史原件，缺失时读取history/images的去元数据版本。两份分别校验哈希，已逐像素核实RGB一致。错误文件不自动回退。不要把展示图的文件名改成原件名。运行清单记录实际发送版本。
- 执行上面的本地检查命令，按需替换成 `-Case ba` 或 `-Case vase -Task keep_view`。检查通过仅确认静态输入，不能验证引擎或API。去掉 `-CheckOnly` 后仍须确认LIVE。直接Python命令 `scripts/semantic_lite.py --local` 没有交互确认，会实际渲染和计费。

## 远程边界

-CheckOnly仅检查Python路径和启动脚本存在，不访问凭据或验证服务器。实际入口调用start-live-demo.ps1，保留A远程Blender、B隧道、C本机HTTP桥、D网页和SFTP。公网端口只在SSH配置workstation中维护。继续要求StrictHostKeyChecking和可信HostKeyAlias。按原流程在主控窗口Ctrl+C或使用scripts/stop-live-demo.ps1停止。详情见[配置指南](team-setup.md)。

代码审查显示LiveExecutor.step已经委托LMH执行，读写位姿和下载新图的链路可以复用。现有远程场景检查锁定HK相机、网格、512方图和EEVEE，未提供可验收的焦距及锚点回读。接入其他场景前需要独立的授权配置、焦距和锚点核对、圆弧代理、真实回图及异常停止验证。保留渲染与下载前后位姿一致性、文件名检查和未知状态不重放机制。禁止用放宽原场景检查代替适配。

## 历史实验工具

日常运行只需上面的入口。历史研究工具 `--prepare`、`--check`、`--live --slot`、`--evaluate` 和 semantic_offline.py、semantic_report.py 仅供持有原始实验档案的维护者使用。显式设置 `HK_LOCAL_PROJECT` 为含原始test-results的项目根目录。旧工具读取waterspeed-20261214/stage2、still-life-20261216以及本工作树test-results/semantic-lite，不能用精简展示数据重建全部记录。旧编号不可覆盖。`--check` 和semantic_offline.py使用模拟模型但会渲染，`--live` 还会产生API费用。独立几何评价在控制结束后执行。

## 动作和策略契约

- 场景在原边界和障碍代理之外，显式提供三维 `anchor` 以及 `orbit.anchor_id` 和 `orbit.max_degrees`。Waterspeed的绑定来自第1帧对象Orbit look-at，执行器复核位置。汽车方向采用Coach场景声明的正面+X、自身左侧+Y。模型只获坐标约定、当前图、目标图、当前位姿、锚点、任务及上轮摘要。场景内部ID和视觉名称分离。
- 例如 `{"name":"orbit","value":30,"unit":"degree"}`。从世界+Z俯视，正值逆时针。幅度下限0.1°，上限取场景配置并受120°硬上限限制。Waterspeed沿用Coach的区间来覆盖已验证的大幅动作，每次仍须通过109个代理和边界校验。新场景不默认启用。程序限制幅度时，同时记录模型原始值和实际动作。拒绝额外参数、替换锚点、缺失依据、退化半径、无效姿态和非有限值。
- 几何为世界Z旋转相机相对锚点的向量。新朝向令局部−Z指向锚点，局部Y沿世界上方向在像平面上的投影，清除原滚转。每段圆心角不超过1°，弦到弧最大距离为 `2r·sin²(Δθ/4)`。将水平障碍盒向外扩张、活动范围向内收缩该距离并加数值余量，检查每段整条弦。保守点相机模型会产生误拒，不能保证任意网格、遮挡或相机体积安全。只提交终点变换，不制作中间动画。
- `validate` 预检后，`step` 重新读取机位、解析授权场景并重检。orbit不可用skip_validate绕过，preview显式拒绝。位置和XYZ欧拉角回读逐分量容差1e−5。固定焦距在本地Blender执行器校验，原远程协议没有新增镜头字段。回读不明或渲染失败时停止，不重放动作。
- VLM每轮只给一份双图观测。必要观察面明显不符时处理方向与幅度，已匹配时调用原 `goal_to_actions(max_actions=1)`。保留水平和垂直各0.02、大小 `max(0.01,0.08×目标高度)`。必要语义要求特征相符、有描述、有依据、非低置信且无环绕建议。方向不确定、反复反转、连续两次无进展、失去主体或反馈不足均停止。模型给出的证据可能错误，联合通过不保证真实三维机位正确。原生best仍按像素分，展示以实际终态为准。

## 网页边界

旧网页的Live入口在 `hk_agent/demo_service.py` 194–250行绑定远程场景、红色主体准入、SFTP预检和Basic路由。保持这一入口不变。后续如真实验收通过，可在服务层新增本地任务选项，只读已批准的场景清单，复用本地CLI执行器。界面展示策略、观察面、建议、实际动作和两类验收结果，首选复用现有事件流。不要把远程Live选择框直接指向本地数据。
