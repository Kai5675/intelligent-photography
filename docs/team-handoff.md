# 智能摄影团队交接

## 先看结果

下载或克隆 `semantic-lite` 后，直接在浏览器打开 [history/index.html](../history/index.html)，或双击根目录的“启动摄影.cmd”选历史展示。默认打开Waterspeed A→B的Semantic-Lite最终轮。页面只读，断网可用，无需安装Python、Blender或配置密钥。GitHub代码浏览页不能直接演示网页。

[D7下载页](https://github.com/Kai5675/intelligent-photography/releases/tag/semantic-lite-d7) · [完整离线网页](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/history-full.zip) [Waterspeed A→B纯运镜视频](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/Waterspeed-AB-orbit.mp4) · [本地场景包](https://github.com/Kai5675/intelligent-photography/releases/download/semantic-lite-d7/local-scenes.zip)

克隆项目后六组实测数据和图片都能直接查看。无需额外的汽车图片包。需要本地摄影只下载local-scenes.zip并解压到项目根目录。只需演示时也可以单独解压history-full.zip。先看“三方对照”，再点“查看逐轮记录”。点击轮次切换、点击照片查看原图。最后一张始终对应真实终点。

## 解决了什么问题

Basic把当前图和目标图交给模型，请它测量主体中心与高度占比。LMH根据误差选择左右摇镜pan、上下摇镜tilt或沿光轴前后移动dolly。相机原地转向可以把车放到画面中央，但不会把拍到的车尾变成车头。

Waterspeed第一阶段用投影真值控制时，Basic左右摇镜约1.865°就满足二维要求，方位仍差100.855°。第二阶段最早的真实任务把内部名waterspeed当成主体，模型误解，未执行动作。网页展示的是另一次独立补测，改用 `the entire blue convertible car`。模型明确写出了车尾和车头，Basic仍按二维条件停止。识别和动作选择需要分开看。

Semantic-Lite每次比较最新图和固定目标图，结合任务、当前机位、锚点、坐标约定和上一轮摘要，输出结构化的观察面判断、部件证据和必要时的环绕建议。程序检查方向、幅度和安全性，最多执行一个动作再拍新图。观察面匹配后沿用原构图控制。LMH v3.3r2+orbit.1新增水平环绕，固定世界高度、水平半径和焦距，重新朝向锚点。它只提交动作终点，过程没有连续录像。原有工具支持的动作不等于Agent会主动使用的动作。

|真实任务|实际动作|最终方位误差|API / 动作 / 渲染|停止与局限|
|---|---|---:|---|---|
|Basic 汽车A→B补测|pan −1.71°|100.855°|2 / 1 / 2|二维达标，仍是车尾|
|Coach 汽车A→B|orbit −110°，下降0.6|9.145°|4 / 2 / 3|第二步后垂直偏差12.43个百分点，动作额度用尽。追加下降0.5未执行|
|Semantic-Lite 汽车A→B|orbit −100°|0.855°|2 / 1 / 2|车尾转到车头，观察面和构图通过|
|Semantic-Lite 汽车B→A|orbit +95°|5.855°|2 / 1 / 2|反向到车尾，宽度占比仍差7.08个百分点|
|Basic 白陶|pan +5°、+4.05°，dolly +0.5两次|未记录|5 / 4 / 5|构图通过|
|Semantic-Lite 白陶|同上|对称主体不据此判定|5 / 4 / 5|保持观察面并精调通过|

汽车两次Semantic-Lite的高度和半径仍分别相差约0.720、0.411场景单位。停止要求取决于任务。仅构图时比较模型测量的水平、垂直中心差（各≤0.02）和高度占比差（≤目标高度占比的8%，下限0.01）。保持或匹配观察面还要通过模型的特征与语义检查。网页里网格投影、真实机位差和像素分是事后评价，不能替代视觉验收。三方任务输入、决策权限和预算不同，样本也少，不能据此排名。Coach仅作历史对照。

## D7真实网页验收

另一次A→B由新网页的开始按钮触发，使用发布场景及仓库参考图。用时90.8秒，3次发送、8477 Token、2次动作、3次渲染。下表单独记录本次结果，历史页仍保留之前六组实测。

|画面|水平环绕动作|独立方位误差|像素分|程序判断|
|---|---|---:|---:|---|
|初始|无|100.855°|0.8730|车尾需要切换到车头|
|第1轮|−90°|10.855°|0.9290|二维达标，模型仍认为偏侧|
|第2轮|−20°|9.145°|0.9208|观察面与构图通过，SEMANTIC_TASK_SATISFIED|

第二步越过了目标方向。实际方位误差略小，但车身宽度占比误差由1.32增至9.70个百分点，像素相似度也下降。最终高度差0.720，水平半径差0.411。此次验证了真实网页反馈与停止机制，不能据此宣称精确复现三维机位。没有重跑或调参。

## 运行和排错

```powershell
git clone --branch semantic-lite --single-branch https://github.com/Kai5675/intelligent-photography.git
Set-Location intelligent-photography
.\启动摄影.cmd -Mode history
```

日常先按[本地说明](semantic-lite.md)安装依赖、准备资产和本机Blender路径。选择菜单2打开本地Gradio网页，网页固定使用Semantic-Lite，可切换场景与任务。可使用预设或上传同场景的目标图，点击开始才真实渲染和调用模型。下列命令只检查配置，去掉最后的检查参数并按提示确认才启动。Basic只做构图。汽车可用ab、ba。远程只开放原HK专用场景的Basic网页，先按[原Demo指南](team-setup.md)安装网页和SFTP依赖，配置workstation和可信主机身份。公网端口只在个人SSH配置中修改。菜单3确认REMOTE后才连接，网页默认Mock。远程检查不代表已连通。

```powershell
.\启动摄影.cmd -Mode local -Strategy semantic-lite -Case ab -Task match_view -CheckOnly
.\启动摄影.cmd -Mode local -Strategy semantic-lite -Case vase -Task keep_view -CheckOnly
.\启动摄影.cmd -Mode local -Strategy basic -Case vase -Task composition_only -CheckOnly
.\启动摄影.cmd -Mode remote -Strategy basic -CheckOnly
```

真实运行前另行确认费用和场景权限。日常本地输出在runs/local。先查run_result.json里的停止原因和预算，再看captures.json与executions中的机位回读和图片。模型记录、原始日志、凭据、本机路径和场景文件不要提交。位姿未知或渲染失败时先检查现场，禁止盲目重放动作。

## 新场景接入

1. 场景负责人冻结场景版本、依赖、帧、引擎、分辨率和固定镜头。用已通过安全校验的动作生成目标，保存初始机位和清晰目标图。把目标位姿、网格投影和独立评分另存到评价目录，禁止输入Agent。
2. 参照configs/local/tasks.json分开填写case_id、scene_id、subject_binding和visual_subject。前者映射内部任务与对象或集合，视觉名称用模型能看懂的外观描述。记录相机起点、图像尺寸和文件SHA256。display_sha256只用于逐像素核实的去元数据参考图。
3. 在configs/local/data/manifest.csv注册唯一任务和场景版本，指向独立场景JSON。按场景单位实测活动边界、最大单步、障碍代理及安全余量。默认不填orbit，allowed_actions仅列已支持动作。确需环绕时单独复核anchor、锚点对象、主体朝向、世界+Z俯视逆时针为正的约定、角度上限和整条圆弧，再同时授权。不可复制汽车边界套用新场景。
4. 目前只开放三组已审查任务。扩展scripts/semantic_worker.py的场景断言及scripts/semantic_lite.py、hk_agent/local_web.py和photography.ps1的案例、模式映射，不能靠改ID冒充已验收场景。先做离线映射、正反方向、碰撞和异常测试，再按批准预算实拍，核对每步新图和位姿。保持控制逻辑不变。
5. 加入历史页时，在scripts/export_history.py补充对应来源和字段映射，指定独立的 `--output` 目录，核对帧哈希、停止原因、成本与实际终点。现有导出器依赖原始档案，仅用于维护。展示索引为history/records.js，图片在history/images。新场景也要更新view.js中的镜头和引擎标签。缺失字段明确标记，确认图片授权、删除元数据并逐文件审查白名单后再发布。

## 建议下一轮验证顺序

1. 场景负责人设计环绕后仍需精调的任务。HK核对收到新图后是否切换回构图控制，目前只做过模拟覆盖。
2. 选择正反面明显的非汽车主体，LMH和场景负责人核对锚点、坐标与圆弧安全。
3. XLY或资源负责人接入普通复杂场景及已有3DGS，报告可见性、尺度和加载性能。点相机代理无法保证没有遮挡。
4. 远端部署负责人和LMH补足焦距、锚点与动作权限验证，单独验收Semantic-Lite远程回图和异常停止。HK跟进明确的策略或接口问题。
5. 实验负责人将新记录加入历史页。暂不扩展升降、径向移动、候选试拍或Scripted。
