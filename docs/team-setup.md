# 队友配置与复现指南

目标：先在自己的Windows电脑运行Mock；获得服务器、模型和本次摄影任务权限后，再启动Live。无需Codex，也无需在本地安装Blender。本分支工具为LMH v3.3r2+orbit.1，远程仅开放Basic；Scripted关闭。

## 一、先运行Mock（不需要任何凭据）

1. 安装64位Python 3.13和Git。打开PowerShell，`python --version`须为3.13。没有加入PATH时，用自己电脑Python3.13的可执行路径替代下文`python`，不必创建相同磁盘目录。
2. 一键启动功能位于`codex/semantic-lite`分支，使用以下命令获取；全新系统重新安装依赖未在本轮验收。

```powershell
$RepositoryUrl = 'https://github.com/Kai5675/intelligent-photography.git'
git clone --branch codex/semantic-lite --single-branch $RepositoryUrl intelligent-photography
Set-Location intelligent-photography
python -m venv .venv
& '.venv/Scripts/python.exe' -m pip install -c constraints.txt -r requirements-demo.txt
& '.venv/Scripts/python.exe' -m pip check
& '.venv/Scripts/python.exe' -B -X utf8 -m hk_agent.demo
```

3. 打开http://127.0.0.1:7860，选择“水平构图调整”，点击开始。正常情况下会看到3轮pan回放、图片变化与结果。也可选“相同构图”观察零动作停止。
4. 停止任务后等待结束，再在启动终端按Ctrl+C关闭网页服务。端口占用时用`--port 7861`，不要结束其他程序。

首次依赖安装需要联网，下载量大于仓库本身；下载慢或中断时保留原错误，不自行升级锁定版本。

Mock使用仓库内固定历史图和本地OpenCV测量，不访问API/SSH/Blender。它不根据新目标生成三维图像，不保证任意上传目标可达。不要删除发布副本中保留的`test-results`图片，它们是运行和测试夹具。

## 二、Live需要先向负责人取得什么

- 当前服务器HostName、SSH公网Port、User及自己的使用授权；不要把密码填进SSH config或Git。
- 通过可信渠道取得**已核实的ED25519主机公钥及指纹**。主机身份与经常变化的公网端口分开。
- 可用的商业模型API Key、确认的模型ID及API地址。
- 当前HK独立Blender实例/进程归属、已验收场景工程位置及本次任务预算。

目前只支持既有共享服务器上的HK彩色几何体场景。负责人应确认当前CPU/内存/GPU余量、相机与场景映射可用。换服务器、账号、场景或远程目录不是简单改一个Host就能完成：远端启动器有源码哈希门禁，HK有场景身份及路径限制，须重新审查。

## 三、模型环境配置

```powershell
& '.venv/Scripts/python.exe' -m pip install -c constraints.txt -r requirements-sftp.txt
Copy-Item -LiteralPath '.env.example' -Destination '.env'  # 仅首次，已有.env不要覆盖
notepad.exe .env
```

在本机填写三项，值不带PowerShell表达式，不写行尾注释：

```dotenv
DASHSCOPE_API_KEY=YOUR_API_KEY
MCP_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1
MCP_MODEL=qwen4-max
```

将YOUR_API_KEY替换成自己的真实密钥，在记事本保存后关闭；不要粘到聊天、截图或Git。然后在**以后启动Demo的同一终端**运行：

```powershell
& './scripts/load-env.ps1'
```

如果当前窗口的执行策略阻止本项目.ps1，可先执行`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`，只影响该窗口，不改系统策略。

脚本只接受上述三项，按字面值加载到当前进程，不执行.env内容，不打印值、不修改全局环境。Mock完全不需要这一步；直接运行Python入口时需自行加载。统一启动入口在当前进程没有密钥且已有.env时会调用同一加载脚本，否则沿用已有环境变量，并可读取现有用户/计算机级模型配置；它不会创建.env。

## 四、SSH配置与可信主机

将`configs/ssh_config.example`段落追加到自己的`$HOME/.ssh/config`，保留已有Host配置；将所有尖括号占位替换为管理员当前提供的值。

```text
Host workstation
    HostName <SERVER_HOST>
    User <SERVER_USER>
    Port <CURRENT_SSH_PORT>
    HostKeyAlias visionlab-workstation
    StrictHostKeyChecking yes
```

`Port`是cpolar的**SSH公网端口**，不是9877、13855或13854。不要把过期端口照抄为长期值。以下命令只显示有效配置，不会登录：

```powershell
ssh -G workstation | Select-String '^(hostname|user|port|hostkeyalias|stricthostkeychecking|userknownhostsfile) '
```

让负责人从已可信的known_hosts提供`visionlab-workstation ssh-ed25519 <公钥>`这一行及其独立核实的指纹；在可信渠道核对一致后，追加到自己`$HOME/.ssh/known_hosts`，不要覆盖其他记录。不使用AutoAddPolicy，不关闭StrictHostKeyChecking。`ssh-keyscan`只能取回候选公钥，不能自行证明服务器身份，不能不比较指纹就导入。

如提示未知密钥或指纹不符，停止并请负责人确认。主机名/端口变化不意味着可以接受任意新密钥。

## 五、SFTP密码文件（只在自己的电脑）

```powershell
$p = Join-Path $HOME '.ssh/visionlab.password'
if (-not (Test-Path -LiteralPath (Split-Path $p))) { New-Item -ItemType Directory -Path (Split-Path $p) | Out-Null }
if (-not (Test-Path -LiteralPath $p)) { New-Item -ItemType File -Path $p | Out-Null }
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls.exe $p /inheritance:r /grant:r "${me}:(R,W)"
notepad.exe $p
```

只写服务器登录密码一行并保存。权限操作失败时先修复本地权限，不继续把密码复制到工程。该文件在项目外，以明文保存是当前短期Demo的明确方案；不要上传或分享整个.ssh目录，项目结束后自行删除。

正式SFTP自动使用`ssh -G workstation`的HostName/Port/User/HostKeyAlias/known_hosts，严格核实身份后密码认证，不搜索SSH Agent或私钥。每个任务复用一个会话，结束关闭；GUI不收集密码。不需要上传公钥或修改远端认证配置。

## 六、恢复现有A/B/C链路

完成前面的依赖、API、SSH及密码文件配置后，在仓库根目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/start-live-demo.ps1'
```

也可以双击`启动Live演示.cmd`。具体行为见[README统一启动说明](../README.md#live统一启动与关闭windows)：检查与复用服务，必要时调用下面的原脚本；C/D后台运行，A/B仍保留必要的人工认证。已有记录通过了网页D真实闭环，但不代表其他服务器或A首次创建已验收。启动后保持主控及A/B交互窗口，以下手动方式继续可用。

本地项目路径由脚本自动计算；以下`D:/Virtual_flat/...`均为**现有服务器**的部署路径，不是队友电脑的路径要求。当前默认工程为`D:/Virtual_flat/hk/tests/photo-20261124-24063744f9/scene.blend`，需负责人确认仍然存在。可用`-SceneFile`指定同一HK场景的其他合规工程路径，但不能据此切换未验收场景。Blender安装位置、远端后端路径及源码哈希也属于现有部署约定；它们变化时应重新审查，不能为了启动直接绕过哈希。

先与其他使用者协调，不能同时从多台电脑操作同一相机。打开仓库所在目录，**先审查，不重复启动Blender**：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/run-mcp-audit.ps1' -Stage53
```

密码只在终端提示时输入。审查读取端口、进程、资源与工程，不启动或终止进程。若已有经过确认的HK实例监听远端13854，跳过A，仅启动B/C。端口监听不等于工具可用，正式任务还会实际读取场景与机位。

**终端A：仅在没有可复用实例且负责人授权时。**将工程路径替换成管理员核实的现有HK工程，路径须符合脚本的HK tests限制；不要使用历史PID或覆盖别人的工程。

```powershell
$SceneFile = 'D:/Virtual_flat/hk/tests/<已确认的工程目录>/scene.blend'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/start-remote-blender.ps1' -Service lmh -SceneFile $SceneFile
```

看到HK_LMH_READY后记下实际PID并保留窗口。脚本的Blender安装位置、HK路径及远端LMH源码哈希属于**当前服务器部署约定**，不是本地电脑的目录要求；门禁失败应停止，不自行更换哈希绕过。

**终端B：SSH转发。**

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/start-blender-tunnel.ps1' -LocalPort 13855 -RemotePort 13854
```

输入SSH密码后静默保持运行正常。转发仅绑定127.0.0.1。这里每次人工启动可以输密码，后续图片由自动SFTP下载，不是逐图SCP。

**终端C：本地HTTP桥。**

```powershell
& '.venv/Scripts/python.exe' -B -X utf8 './scripts/start-lmh-bridge.py'
```

看到LMH_HTTP_READY后保持打开。链路是：本地9877→本地13855→SSH→远端127.0.0.1:13854。不要对公网开放Socket或HTTP桥，不重建MCP系统。端口占用时先找负责人，不能结束未知进程。

## 七、启动Live网页及操作

新终端进入仓库，加载自己的.env；在本次预算获准后运行：

```powershell
& './scripts/load-env.ps1'
& '.venv/Scripts/python.exe' -B -X utf8 -m hk_agent.demo --allow-api --allow-remote --allow-live-vlm --api-budget 5 --live-action-cap 4 --max-iterations 4
```

三个授权标志必须齐全，否则不能开放Live。网页打开和模式选择本身不发API或摄影动作。选择Live后：

建议第一次先选**基准构图A**，将API上限设为1、动作上限设为0，确认真实初始图可渲染、下载且零动作停止。成功后再选**大幅水平目标D**，API上限5、动作/迭代上限4；观察新图逐轮变化，不把进入控制容差等同于严格摄影质量。不要同时运行别人的相机任务。

1. 选择预设目标A/C/D，或者上传同一个HK场景、同一个red_cube的512×512图片；上传须确认来源。红色主体检查不是通用场景匹配器。
2. 选择主体位置/大小及预算。A强制0动作。API上限1～5、动作上限0～4，网页不能突破启动授权；渲染上限是任务动作上限＋1。
3. 点击开始。初始化核对模型配置、真实场景/机位与SFTP，不额外发API探测；随后reset并实际渲染、下载初始图。
4. 逐轮观察VLM构图、动作、误差、当前图和历史最优。当前/目标图片均来自实际任务输入，不把历史回放当成本次渲染。文字任务说明只留档，Basic仍由所选数值需求控制。
5. 停止按钮阻止后续提交，不能立即撤回已经发出的请求。等任务完成及资源释放后再切换或重置；浏览器重置不操作相机，正常结束保留最终机位。

任务记录位于`test-results/demo/<唯一编号>/`，包含events、result及冻结图片，默认不入Git。相似度不是美学评分；预算用尽不等于构图达标。

## 八、结束、重连和常见问题

统一启动时：先在网页停止任务并等结束，再在主控Ctrl+C，或另开终端执行`powershell.exe -NoProfile -ExecutionPolicy Bypass -File './scripts/stop-live-demo.ps1'`。等待主控显示`STOPPED`后退出；只按D→C→B清理本次创建的本地进程，远端Blender与既有服务保留。`STOP_DEFERRED`表示状态忙碌或无法确认，依赖服务不会强制关闭；检查网页/日志后再次请求停止，不直接关主控窗口。

- 正常结束后SFTP自动关闭。先停止并等待任务结束，再关闭Demo终端；然后按需要在C/B终端Ctrl+C关闭自己的桥和隧道，它们不会保证同时关闭远端Blender。
- 复用他人的HK实例时不要停止远端进程。仅自己本次启动、实际PID和归属已核实且获准时，可执行`start-remote-blender.ps1 -Service lmh -StopPid <实际PID>`；不确定则请负责人处理，不注销共享用户。
- 公网端口变更：先安全结束任务，修改个人SSH config的Port，重建B（必要时C）。新SFTP会话读取新配置；任务中检测到变化会停止，不跨服务器继续动作。无需重新导入相同HostKeyAlias密钥，也不应放宽身份检查。
- API失败：检查当前终端已加载配置及账户权限；失败请求也计预算，不自动换模型或无限重试。
- SSH认证失败：先核对`ssh -G workstation`的账号与最新端口，检查项目外密码文件是否为UTF-8单行；A/B窗口人工输入的密码与文件应对应同一账户。认证失败不自动反复尝试，不降低主机校验，也不改远端认证文件。
- 端口冲突：13855/9877已有未知服务时启动器拒绝复用，核实归属后由本人关闭；7860被无关应用占用时会选7861～7869，浏览器打开的是主控打印的实际URL。没有空闲网页端口则停止，不结束占用进程。
- 下载失败：不会重复摄影动作；旧图/旧评分无效，读回位姿。最多一次明确网络中断重连/同文件补传，认证或密钥错误不重试，也不自动退回交互SCP。
- 主体或场景不匹配、资源不足、机位未知：停止，保留原记录，不通过改默认坐标、修改LMH源码或强行复位掩盖错误。

## 九、测试与发布边界

```powershell
& '.venv/Scripts/python.exe' -B -X utf8 -m unittest discover -s tests
Push-Location lmh
& '../.venv/Scripts/python.exe' -B -X utf8 selftest.py
Pop-Location
```

完整测试安装SFTP依赖后执行，使用模拟网络依赖，不需要真实API/服务器。发布副本中的部分历史JSON保留原始绝对路径用于证据追溯，历史分析工具只按本仓库位置解析资源，不要求建立原作者目录。

Mock和CLI不依赖原开发路径；Live仍依赖外部账户、网络、远端已部署的HK场景及任务授权。网页D已有真实工程验收证据，本次发布检查不新增API、SSH登录或渲染。任务C/E等新版摄影效果及复杂场景仍需单独验证。扩展新场景须有权威manifest、真实边界/障碍、相机与主体约定及独立验收，不能只换一张图。
