# Semantic-Lite本地摄影入口

开发分支 `semantic-lite` 基于 `48fcd3c844943a628a79c3246333c343b637e0e6`。本地入口使用本分支的执行器和配置。原Basic和远程网页继续可用。先看[团队交接](team-handoff.md)了解实验结论。

## 日常运行与离线检查

在当前工作树根目录双击 `启动摄影.cmd`，或用下面的PowerShell命令。三条命令都只检查入口，不会打开浏览器、运行Blender、发送API或启动SSH。去掉 `-CheckOnly` 可使用对应入口。不要将历史实验的 `--check` 当成这里的离线检查，它会启动真实Blender渲染。

```powershell
.\启动摄影.cmd -Mode history -CheckOnly
.\启动摄影.cmd -Mode local -Strategy semantic-lite -Case ab -Task match_view -CheckOnly
.\启动摄影.cmd -Mode remote -Strategy basic -CheckOnly
```

本地网页固定使用Semantic-Lite；Basic可通过原CLI运行，只支持 `composition_only`。Semantic-Lite也支持纯构图，汽车ab及ba默认 `match_view`，白陶vase默认 `keep_view`。这两条汽车路线参考面不同，因此不用于保持观察面。白陶参考只做同面精调，场景未授权环绕。不支持的组合会在启动前拒绝，不自动切换到远程。

本地入口先核对可执行文件、场景与目标哈希、主体绑定和配置，再显示预算。点击网页“开始摄影”才启动单次真实运行，使用进程中的模型配置，密钥缺失时可从当前工程未跟踪的.env加载。Basic最多5次请求、4个动作、5张图，Semantic-Lite最多6次请求、5个动作、6张图。每次写入独立的 `runs/local/<日期时间>-<案例>-<策略>-<唯一编号>/`，目录会显示在终端。查看run_result.json、captures.json、executions下的PNG及native/result.json。日常运行不占用历史take编号，不自动评估或更新历史网页。

## 从干净克隆准备本地摄影

Windows、Python 3.13、Blender 5.3.1。下载[官方Blender](https://www.blender.org/download/)，按本机情况配置路径。以下操作只在首次安装时执行。已有配置请保留。

```powershell
python -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -c constraints.txt -r requirements-demo.txt
if (!(Test-Path configs/blender.local.json)) { Copy-Item configs/blender.example.json configs/blender.local.json }
```

把 `configs/blender.local.json` 的 `executable` 填为自己的blender.exe完整路径，建议用正斜杠。也可临时设置 `HK_BLENDER_EXE`。解析顺序为环境变量、本仓库配置、已指定的HK_LOCAL_PROJECT配置、PATH。菜单可复用同一Git主工作区配置和虚拟环境，优先本仓库的.venv-demo、.venv。后台运行启用factory-startup和disable-autoexec。本地网页使用Gradio，不需要SSH、MCP或SFTP。真实计费前按[模型配置](team-setup.md)在本机进程或未跟踪的.env提供DASHSCOPE_API_KEY，仅用可信HTTPS端点，本地策略固定qwen4-max。

### 获取场景和图片

[D7下载页](https://github.com/Kai5675/intelligent-photography/releases/tag/semantic-lite-d7) · [完整离线网页](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/history-full.zip) [Waterspeed A→B纯运镜视频](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/Waterspeed-AB-orbit.mp4) · [本地场景包](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/local-scenes.zip)

程序不自动下载。完整仓库已有六组记录和21张图片。只看历史的人无需本地场景，也无需Python。使用本地摄影的队友将local-scenes.zip解压到仓库根目录，保留目录结构。已有旧原件可继续使用，请勿覆盖。两个新场景只清理了内嵌的本机路径，启动时按版本校验哈希，文件变动会拒绝运行。

|包名|独立用途|字节数|SHA256|
|---|---|---:|---|
|history-full.zip|无仓库时单独解压，打开history/index.html|5532999|0f5276a95be4dd6b8e377a006bb7c19409e3b3072ef8f667e50518bf3adf9a44|
|local-scenes.zip|本地摄影的两份场景，目标图已在仓库内|4835019|49cc78adc31690d6951a9ad5a405e6b9587d49846c202f86176ac792611d8712|

```powershell
Get-FileHash .\local-scenes.zip
Expand-Archive .\local-scenes.zip -DestinationPath .
.\启动摄影.cmd -Mode local -Case ab -CheckOnly
.\启动摄影.cmd -Mode local -Case ba -CheckOnly
.\启动摄影.cmd -Mode local -Case vase -CheckOnly
```

- 汽车用 `assets/local/waterspeed/scene.blend`，源自[团队Coach归档](https://github.com/Kai5675/intelligent-photography/blob/7572a3f8f611240d48d4fea616bb24195373ffdb/docs/assets/coach-original.zip)。项目负责人已确认Waterspeed允许对外再分发。保留原主体方向和Orbit look-at对象。不要用Coach归档中的预览图替换实测参考。
- 白陶用 `assets/local/window_vase/scene.blend`。本项目自搭摄影棚使用Poly Haven的[Ceramic Vase 02](https://polyhaven.com/a/ceramic_vase_02)和[Wood Table 001](https://polyhaven.com/a/wood_table_001)，2K，按[官方CC0许可](https://polyhaven.com/license)使用。原始模型和材质不含灯光、相机和场景配置，复现实验须使用已打包的场景。可单独向项目方索取这个文件。白陶目标图已在Git中。
- 可将环境变量 `HK_PHOTO_ASSETS` 设为包含上述两个场景目录的绝对路径。优先使用该资产根目录下 `ab/target.png`、`ba/target.png` 或 `vase/target.png` 的历史原件，缺失时读取history/images的去元数据版本。两份分别校验哈希，已逐像素核实RGB一致。错误文件不自动回退。不要把展示图的文件名改成原件名。运行清单记录实际发送版本。
- 执行上面的本地检查命令，按需替换成 `-Case ba` 或 `-Case vase -Task keep_view`。检查通过仅确认静态输入，不能验证引擎或API。去掉 `-CheckOnly` 打开本地网页。直接Python命令 `scripts/semantic_lite.py --local` 没有交互确认，会实际渲染和计费。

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

## 本地网页操作

1. 启动本地模式后浏览器自动打开，终端显示实际地址。默认从127.0.0.1的7870～7879中选空闲端口，重复启动同一项目会提示使用已有窗口。可传 `-NoBrowser` 手动打开。直接打开history/index.html即可离线浏览。菜单在安装项目Python时提供回环服务，以便按需生成历史视频。
2. 选择场景、预设目标和摄影任务。切换场景会清除上传和上次结果。汽车要求480×270、37mm，白陶要求512×512、44mm。自定义目标请上传10MB以内单张PNG或JPEG。系统核对格式、尺寸并去除元数据，使用者确认同场景、同主体、同镜头及观察面要求。系统无法单靠图像可靠证明来源或可达性。
3. 点击开始会实际发送图片并计费。查看当前图、目标图、模型判断、构图误差、动作和逐轮表格。请求、渲染和动作分别计数。停止等待在途操作，不强制终止Blender。任务结束可下载结构化JSON，最终图只显示最后有效机位。重置不删除日志。关浏览器不会停任务，先停止并等任务结束，再在主控终端按Ctrl+C。
4. 已有视频可直接播放、下载。需要生成时，在带本机服务的历史页或实时任务结束后的“运镜视频”中点击生成。需要已校验的场景、回读轨迹与本机Blender。摄影指导只采用带有效回图的执行动作。生成按轨迹缓存于runs/videos；补渲染使用独立进程。Coach轨迹暂未适配其独立执行工具。
5. 本地网页由hk_agent/local_web.py调用与CLI相同的运行函数，复用DemoJob及事件队列。模型请求、相机回执和结构化状态分别留在model_requests.jsonl、executions和native中，勿将原始资料公开。远程仍由原demo_service.py负责，只接受已验收的HK专用场景。
