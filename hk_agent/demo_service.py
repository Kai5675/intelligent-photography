"""Local demo orchestration. Gradio stays outside the Agent and this module.

Mock replay and explicitly authorized Live tasks share the existing Agent loop.
"""

from copy import deepcopy
from dataclasses import dataclass, field
import json
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
import time
import uuid

from .adapters import ROOT, CommercialModel, FixtureModel, ImageStore, LMHTools, MockExecutor, PairAnalyzer, load_scene
from .core import Agent, AgentFault, Config, same_pose
from .live import OpenCVRedFixtureMeasurement, configured_live_executor
from .demo_live import LivePolicy, TaskBudget, CameraLease, check_model_configuration

NOTICE = '模拟运行 · 本地构图测量＋历史图片回放 · API 0 / 远程连接 0 / 新渲染 0'
LIVE_NOTICE = 'Live真实摄影 · VLM分析＋Blender新渲染＋SFTP自动下载；开始时复位，结束保留最终机位。'
DEFINITION = json.loads((ROOT/'configs/demo.json').read_text(encoding='utf-8'))
PRESETS = DEFINITION['presets']
REASONS = {
    'SEMANTIC_TASK_SATISFIED': '本次要求的观察面及构图条件已满足。',
    'BASIC_COMPOSITION_SATISFIED': '所选构图指标已进入本任务容差；不等于严格摄影质量达标。',
    'MAX_ITERATIONS': '已达到动作上限，尚不能据此认定构图达标。',
    'NO_IMPROVEMENT': '连续多轮像素相似度未改善，已停止调整。',
    'USER_STOPPED': '已在安全边界响应停止请求；不会再执行下一动作。',
    'EXECUTION_OR_IMAGE_FAILED': '执行或取图失败；当前旧图与评分已作废，不重放摄影动作。',
    'UNSUPPORTED_FIXTURE': '本轮测量仅支持红色立方体red_cube，不能可靠测量其他主体。',
    'SUBJECT_NOT_MEASURED': '图片中未可靠识别到红色主体，已停止。',
    'POSE_UNKNOWN': '无法确认相机位姿，已停止。',
    'UNSUPPORTED_REQUIREMENT': '需求不在当前Basic支持范围内，未执行动作。',
    'API_BUDGET_EXHAUSTED': 'API预算已用完，不再提交无法分析反馈的摄影动作。',
    'MISSING_API_KEY': '当前Demo进程没有模型密钥环境变量，未发送模型请求。',
    'WRONG_REMOTE_SCENE': '远程场景与HK已验收测试场景不一致，未开始摄影。',
    'AUTHENTICATION_FAILED': 'SFTP认证失败；未自动切换到交互式SCP。',
    'API_HTTP_ERROR': '模型服务返回错误；没有自动重试。',
}


def preset(key):
    if key not in PRESETS:
        raise AgentFault('INVALID_INPUT', 'Unknown demo task')
    item = PRESETS[key]
    result = {**PRESETS.get(item.get('reuse'), {}), **item}
    result['initial'] = str(ROOT/result['initial'])
    result['target'] = result['initial'] if result.get('behavior') == 'same' else str(ROOT/result['target'])
    result['frames'] = [str(ROOT/p) for p in result['frames']]
    return result


@dataclass
class DemoJob:
    owner: str
    output: Path
    updates: Queue = field(default_factory=Queue)
    cancel: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    latest: dict = field(default_factory=dict)
    thread: Thread | None = None
    mode: str = 'mock'
    lease: object = None
    budget: object = None


class DemoAgent(Agent):
    """A demo-only event bridge; the inherited Basic decision loop is unchanged."""
    def __init__(self, *, job, delay, **kwargs):
        self.job, self.delay = job, delay
        super().__init__(**kwargs)

    def log(self, event, **fields):
        if self.job.budget:
            self.state['budgets'] = self.job.budget.snapshot()
            self.state['api_requests_used'] = self.job.budget.used['api']
            self.state['new_renders'] = self.job.budget.used['renders']
        if event == 'api_response':
            self.state.setdefault('api_statistics', []).append({k:deepcopy(fields.get(k))
                for k in ('request_number','seconds','model','usage','http_status')})
        if event == 'transfer_closed':
            self.state['transfer_statistics'] = deepcopy(fields.get('stats', {}))
        super().log(event, **fields)
        self.job.updates.put(json.loads(self.clean({'event':event, 'fields':fields, 'state':self.state})))

    def initialize(self):
        if self.job.cancel.is_set():
            self.stop('USER_STOPPED')
            return False
        return super().initialize()

    def analyze_current(self):
        # Cooperative cancellation never interrupts a partial camera operation.
        if self.job.cancel.wait(self.delay):
            raise AgentFault('USER_STOPPED', 'Stop requested at observation boundary')
        result = super().analyze_current()
        if self.job.cancel.is_set():
            raise AgentFault('USER_STOPPED', '模型请求已经结束，停止后不再生成或提交下一动作。')
        return result

    def execute_action(self, action):
        if self.job.cancel.is_set():
            self.stop('USER_STOPPED')
            return False
        if self.job.budget:
            try:
                self.job.budget.ensure_action_available()
            except AgentFault as error:
                self.stop(error.reason, error)
                return False
        return super().execute_action(action)


class DemoController:
    """One task per application process, with browser-session ownership."""
    def __init__(self, output_root=ROOT/'test-results/demo', *, live_policy=None,
                 camera_lock=ROOT/'tools/runtime/demo-camera.lock', evidence_scope='production'):
        self.output_root = Path(output_root)
        self.lock = Lock()
        self.active = None
        self.jobs = {}
        self.accepting_tasks = True
        self.live_policy = live_policy or LivePolicy()
        self.camera_lock = camera_lock
        self.evidence_scope = evidence_scope

    def start(self, owner, key='horizontal', target=None, subject='red_cube',
              description='', requirements=('center', 'height_ratio'), max_iterations=4, delay=.65,
              *, mode='mock', api_budget=None, target_confirmed=False):
        if mode not in ('mock','live'):
            raise AgentFault('INVALID_INPUT', '运行模式只能为Mock或Live。')
        if mode == 'live':
            self.live_policy.validate()
            if type(max_iterations) is not int or not 0 <= max_iterations <= self.live_policy.max_iterations:
                raise AgentFault('INVALID_CONFIG', '动作数超过本进程启动时授权的迭代上限。')
            api_budget = self.live_policy.api_budget if api_budget is None else api_budget
            if type(api_budget) is not int or not 1 <= api_budget <= self.live_policy.api_budget:
                raise AgentFault('INVALID_CONFIG', 'API预算超过本进程启动授权。')
            if key in ('stalled','failure'):
                raise AgentFault('INVALID_INPUT', '异常及无改善回放任务仅可用于Mock。')
            if key == 'same' and max_iterations != 0:
                raise AgentFault('INVALID_CONFIG', '基准构图A仅允许零动作；请将动作上限设为0。')
            if subject != 'red_cube':
                raise AgentFault('UNSUPPORTED_FIXTURE', 'Live Demo仅开放已验收的HK红色立方体场景。')
            if target and target_confirmed is not True:
                raise AgentFault('TARGET_CONFIRMATION_REQUIRED', '上传目标须确认来自当前HK场景并以同一红色立方体为主体。')
        if type(max_iterations) is not int or not 0 <= max_iterations <= 6:
            raise AgentFault('INVALID_INPUT', '动作上限必须为0～6的整数')
        if not isinstance(delay, (int, float)) or not 0 <= delay <= 2:
            raise AgentFault('INVALID_INPUT', '回放间隔必须为0～2秒')
        item = preset(key)
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 100:
            raise AgentFault('INVALID_INPUT', '请输入有效主体名称')
        if not isinstance(description, str) or len(description) > 2000:
            raise AgentFault('INVALID_INPUT', '任务说明最长2000字')
        if not isinstance(requirements, (tuple, list)) or not requirements or set(requirements)-{'center', 'height_ratio'}:
            raise AgentFault('INVALID_INPUT', '请选择受支持的构图需求')
        with self.lock:
            if not self.accepting_tasks:
                raise AgentFault('DEMO_SHUTTING_DOWN', '演示服务正在关闭，不再接受新任务。')
            if self.active is not None:
                raise AgentFault('DEMO_BUSY', '已有任务运行中；请先停止并等待其结束。')
            output = self.output_root/('demo-'+uuid.uuid4().hex[:12])
            job = DemoJob(owner, output)
            job.mode = mode
            if mode == 'live':
                job.lease = CameraLease(self.camera_lock)
                job.budget = TaskBudget(job, api_budget, max_iterations)
            self.active = job
            self.jobs[owner] = job
            # Keep completed browser sessions bounded without removing evidence on disk.
            for other in list(self.jobs):
                if len(self.jobs) <= 64:
                    break
                if other != owner and self.jobs[other].done.is_set():
                    del self.jobs[other]
            job.thread = Thread(target=self._run, args=(job, item, target, subject.strip(),
                description, list(requirements), max_iterations, delay), daemon=True, name='hk-demo-task')
            try:
                job.thread.start()
            except Exception:
                self.active = None
                self.jobs.pop(owner, None)
                if job.lease:
                    job.lease.close()
                raise
            return job

    def _run(self, job, item, target, subject, description, requirements, limit, delay):
        agent = executor = None
        started = time.monotonic()
        try:
            job.output.mkdir(parents=True, exist_ok=False)
            config_path = self.live_policy.config if job.mode == 'live' else ROOT/DEFINITION['scene_config']
            raw = json.loads(Path(config_path).read_text(encoding='utf-8'))
            scene = load_scene(raw['case_id'], {k:ROOT/v for k,v in raw['case_scenes'].items()}, ROOT/raw['manifest'])
            # Freeze the selected input before any Agent action. Invalid images fail locally.
            store = ImageStore(job.output/'frames')
            chosen = store.freeze(target or item['target'], 'DEMO_LOCAL_TARGET_NOT_NEW_RENDER', 'target-input')
            if chosen['size'] != [512, 512]:
                raise AgentFault('INVALID_INPUT', '目标图片须为512×512；本轮不自动裁剪或缩放。')
            if job.mode == 'live':
                # Target-only admission check, never VLM observations or control inputs.
                OpenCVRedFixtureMeasurement().measure(chosen['path'], subject)
                if raw['subject'] != subject or raw['case_id'] != 'hk_color_geometry':
                    raise AgentFault('SCENE_MAPPING_MISMATCH', 'Demo只开放已验收的HK测试场景。')
                check_model_configuration()
                model = CommercialModel(budget=job.budget.limits['api'], permit_api=True, request_guard=job.budget)
                tools = LMHTools()
                executor = configured_live_executor(tools, raw, job.output, transfer='sftp', budget=job.budget)
                if executor.scene != scene:
                    raise AgentFault('SCENE_MAPPING_MISMATCH', 'Agent与执行器场景配置不一致。')
                limits = dict(raw['limits'])
                limits.update(max_iterations=limit, requirements=requirements, route='basic')
                agent = DemoAgent(job=job, delay=0, tools=tools, analyzer=PairAnalyzer(model),
                    executor=executor, images=store, scene=scene, case_id=raw['case_id'], subject=subject,
                    target=chosen['path'], output=job.output, config=Config(**limits))
                agent.state.update(mode='live', model_adapter='api', execution_adapter='live',
                    evidence_scope=self.evidence_scope, simulation_notice=LIVE_NOTICE,
                    task_description=description, demo_target_input=chosen,
                    camera_policy={'initialize':'reset_and_render','on_finish':'keep_final_pose'},
                    control_scope='LMH v3.3r2 configured adaptive control; target pose never supplied')
                executor.audit = model.audit = agent.log
                agent.log('task_initialized', mode='live', subject=subject,
                          scene_file=str(executor.scene_file), description=description)
                job.budget.check_stop()
                agent.log('preflight_started', checks='model configuration / scene / pose / SFTP')
                executor.ensure_scene()
                agent.state['preflight_pose'] = executor.read_pose()
                job.budget.check_stop()
                executor.transfer.connect()
                agent.log('preflight_completed', pose=agent.state['preflight_pose'],
                          api_probe_sent=False, target_admission='HK red subject visible; user confirms uploaded scene')
                agent.run()
                return
            frames = item['frames'][:]
            frames += [frames[-1]] * max(0, limit-len(frames))
            outcomes = [{'frame':f} for f in frames]
            if item.get('behavior') == 'stalled':
                outcomes = [{'frame':item['initial']}] * limit
            elif item.get('behavior') == 'failure':
                outcomes = [{'error':'DEMO: simulated image acquisition failure after motion'}]
            tools = LMHTools()
            executor = MockExecutor(tools, scene['start_pose'], item['initial'], outcomes)
            agent = DemoAgent(job=job, delay=delay, tools=tools,
                analyzer=PairAnalyzer(FixtureModel(OpenCVRedFixtureMeasurement())),
                executor=executor, images=store, scene=scene, case_id=raw['case_id'], subject=subject,
                target=chosen['path'], output=job.output,
                config=Config(max_iterations=limit, requirements=requirements, **DEFINITION['control']))
            agent.state.update(mode='mock', route='basic', simulation_notice=NOTICE,
                model_adapter='fixture_opencv', execution_adapter='mock', task_description=description,
                demo_target_input=chosen,
                api_requests_used=0, remote_connections=0, new_renders=0, control_scope=DEFINITION['control_scope'])
            agent.log('task_initialized', mode='mock', subject=subject, description=description,
                      scene_file=str(ROOT/raw['case_scenes'][raw['case_id']]), replay=item['label'])
            agent.run()
        except Exception as error:
            if agent is not None:
                agent.stop(getattr(error, 'reason', 'DEMO_FAILED'), error)
            else:
                state = {'status':'STOPPED', 'stop_reason':getattr(error,'reason','INVALID_INPUT'),
                    'iterations':0, 'current':None, 'best':None, 'actions':[],
                    'errors':[{'message':str(error)}], 'simulation_notice':NOTICE if job.mode=='mock' else LIVE_NOTICE,
                    'mode':job.mode, 'evidence_scope':self.evidence_scope,
                    'api_requests_used':0, 'remote_connections':0, 'new_renders':0}
                state = json.loads(Agent.clean(None, state))
                (job.output/'result.json').write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
                job.updates.put({'event':'stop','fields':{},'state':state})
        finally:
            try:
                if job.mode == 'live' and executor is not None:
                    try:
                        try:
                            current = (agent.state.get('current') or {}) if agent else {}
                            if current.get('valid'):
                                try:
                                    final_pose = executor.read_pose()
                                except Exception as error:
                                    agent.state['current'] = {'pose':None,'image':None,'score':None,'composition':None,'valid':False}
                                    agent.stop('POSE_UNKNOWN', error)
                                else:
                                    agent.state['final_pose'] = final_pose
                                    if not same_pose(final_pose,current['pose']):
                                        agent.state['current'] = {'pose':final_pose,'image':None,'score':None,'composition':None,'valid':False}
                                        agent.stop('FINAL_POSE_MISMATCH', '任务结束前机位发生变化，旧图与评分已作废。')
                        finally:
                            executor.close()
                    except Exception as error:
                        if agent is not None:
                            agent.stop('RESOURCE_RELEASE_FAILED', error)
                if agent is not None:
                    agent.state['demo_seconds'] = round(time.monotonic()-started, 4)
                    agent.persist()
                    job.updates.put(json.loads(agent.clean({'event':'finished','fields':{},'state':agent.state})))
            finally:
                if job.lease:
                    job.lease.close()
                # Release ownership even if persistence fails (for example, a full disk).
                with self.lock:
                    if self.active is job:
                        self.active = None
                    job.done.set()

    def lifecycle_status(self):
        with self.lock:
            return {'busy':self.active is not None, 'accepting_tasks':self.accepting_tasks}

    def begin_shutdown(self):
        """Stop admission first; let the original Agent finish its safe boundary."""
        with self.lock:
            self.accepting_tasks = False
            if self.active is not None:
                self.active.cancel.set()
            return {'busy':self.active is not None, 'accepting_tasks':False}

    def stop(self, owner):
        with self.lock:
            if self.active is None:
                return '当前没有运行中的任务。'
            if self.active.owner != owner:
                return '另一个浏览器会话正在运行任务，不能代其停止。'
            self.active.cancel.set()
            return '已请求停止；等待当前安全边界，不会强制中断或重复执行动作。'

    def reset(self, owner):
        with self.lock:
            if self.active is not None:
                raise AgentFault('DEMO_BUSY', '任务尚未结束，请先停止并等待。重置不会强制中断任务。')
            self.jobs.pop(owner, None)


def stop_detail(state):
    reason = state.get('stop_reason')
    if reason == 'BASIC_COMPOSITION_SATISFIED':
        limits = (state.get('current') or {}).get('composition_tolerances')
        if limits:
            return (f"所选构图指标已进入本任务容差：位置{limits['center']:.4f}、大小占比差{limits['height_ratio']:.4f}。"
                    '这不等于严格摄影质量达标。')
    return REASONS.get(reason,reason)


def explain(update):
    """Human-readable notes from existing structured data, never another API call."""
    event, fields = update['event'], update['fields']
    live = update['state'].get('mode') == 'live'
    if event == 'preflight_started':
        return '正在检查场景、实际机位与SFTP；仅检查模型配置，不发送额外API探测请求。'
    if event == 'preflight_completed':
        return '初始化检查通过；下一步将复位至场景基准并渲染本次初始图。'
    if event == 'api_request_reserved':
        return f"VLM正在分析本次图片（第{fields['request_number']}次请求）；等待期间停止不能撤回已发请求。"
    if event == 'render_completed':
        return '本次渲染已完成，正在下载与校验；下载成功前不使用这张图片。'
    if event == 'capture_downloaded':
        return '图片下载和校验完成，已核对对应的实际机位。'
    if event == 'transfer_closed':
        return '本任务图片连接已释放；不自动恢复相机。'
    if event == 'composition_evaluated':
        errors = fields['snapshot']['composition_error']
        return '测量当前图与目标图：水平差{horizontal:.4f}，垂直差{vertical:.4f}，主体高度占比差{height_ratio:.4f}。'.format(**errors)
    if event == 'translation':
        result = fields['result']
        return '动作建议：'+('；'.join(a.get('why', a['name']) for a in result.get('actions', [])) or str(result.get('reason', result['status'])))
    if event == 'validation':
        return '动作校验：'+('通过，使用当前'+('实际' if live else '模拟')+'位姿及场景边界。' if fields['verdict']['ok'] else '拒绝：'+fields['verdict'].get('reason',''))
    if event == 'step_requested':
        a = fields['action']
        return f"执行{'真实' if live else '模拟'}动作：{a['name']} {a['value']:+g} {a['unit']}。"
    if event == 'observation':
        return f"已取得第{update['state']['iterations']}轮{'新渲染' if live else '回放'}图片；像素相似度{fields['snapshot']['score']:.4f}。"
    if event == 'stop':
        reason = update['state']['stop_reason']
        return '停止：'+stop_detail(update['state'])+' '+str(fields.get('error') or '')
    return ''


def empty_view(key='horizontal', mode='mock'):
    item = preset(key)
    return {'current':item['initial'] if mode=='mock' else None, 'target':item['target'],
            'mode':mode, 'status':'待开始 · '+('模拟运行' if mode=='mock' else 'Live真实摄影'),
            'round':0, 'metrics':'等待Agent分析当前图与目标图。', 'rows':[], 'notes':[],
            'history':[], 'best':None, 'final':None, 'budgets':'尚未消耗任务预算。',
            'analysis':'等待本轮构图分析。', 'summary':'请选择任务后开始摄影。', 'result':None,
            'busy':False, 'captures':[], 'started':False,
            'control_note':'重置只清空界面，不改变相机或删除记录。Live开始时复位，结束保留最终机位。'}


def consume(view, job):
    view = deepcopy(view)
    while True:
        try:
            update = job.updates.get_nowait()
        except Empty:
            break
        state = update['state']
        live = state.get('mode') == 'live'
        scope = ('离线依赖模拟 · 非真实摄影成果' if state.get('evidence_scope') == 'offline_fixture' else
                 'Live真实摄影' if live else '历史回放')
        job.latest = state
        view['round'] = state['iterations']
        current = state.get('current') or {}
        budget = state.get('budgets')
        if budget:
            view['budgets'] = '　 ·　 '.join(f"{label} {budget['used'][name]}/{budget['limits'][name]}"
                for name,label in (('api','API'),('actions','正式动作'),('renders','渲染')))
        if update['event'] == 'analysis':
            data = update['fields']['analysis']
            view['analysis'] = '\n\n'.join(f"**{label}**：主体中心 {data[key]['center']}，高度占比 {data[key]['height_ratio']:.4f}"
                for key,label in (('current','VLM当前构图' if live else '当前构图'),('target','目标构图')))
        view['current'] = current.get('image', {}).get('path') if current.get('valid') and current.get('image') else None
        if state.get('target_image'):
            view['target'] = state['target_image']['path']
        if state.get('best'):
            view['best'] = state['best']['image']['path']
        note = explain(update)
        if note:
            view['notes'].append(f"**第{state['iterations']}轮** · {note}")
        if update['event'] == 'observation':
            image = update['fields']['snapshot']
            view['metrics'] = f"本轮图片已取得，等待构图分析；当前像素相似度 {image['score']:.4f}。"
            if image['capture_id'] not in view['captures']:
                view['captures'].append(image['capture_id'])
                view['history'].append((image['image']['path'], f"第{state['iterations']}轮 · {scope} · 相似度{image['score']:.4f}"))
        if update['event'] == 'composition_evaluated':
            snapshot = update['fields']['snapshot']
            errors = snapshot['composition_error']
            target_height = update['fields']['target']['height_ratio']
            relative = errors['height_ratio']/target_height if target_height > 0 else None
            previous = view['rows'][-1] if view['rows'] else None
            action = state['actions'][-1]['action'] if state['actions'] else None
            action_text = f"{action['name']} {action['value']:+g} {action['unit']}" if action else '初始观测'
            view['rows'].append([state['iterations'], action_text, round(errors['horizontal'], 5),
                round(errors['vertical'], 5), round(errors['height_ratio'], 5), snapshot['score']])
            if previous:
                changes = [previous[i]-view['rows'][-1][i] for i in (2,3,4)]
                view['notes'].append('**效果检查** · 水平/垂直/大小误差变化（正值表示改善）：'
                                    + ' / '.join(f'{x:+.4f}' for x in changes)+'。')
            view['metrics'] = (f"**水平误差** {errors['horizontal']:.4f}　 ·　 **垂直误差** {errors['vertical']:.4f}"
                               f"　 ·　 **高度占比误差** {errors['height_ratio']:.4f}　 ·　 **像素相似度** {snapshot['score']:.4f}")
            view['metrics'] += '　 ·　 **大小相对误差** '+(f'{relative:.2%}' if relative is not None else '不定义（目标高度为0）')
        if not current.get('valid') and state.get('status') == 'STOPPED':
            view['metrics'] = '当前图像与评分无效；历史记录与历史最优仅作留档，不能当作当前观测。'
        if state.get('backend') == 'local':
            event = update['event']
            if event == 'observation':
                view['analysis'] = '正在等待本轮模型反馈。'
            elif event == 'analysis':
                from html import escape
                a = update['fields']['analysis']
                labels = {'matched':'相符', 'mismatched':'不同', 'uncertain':'不确定'}
                view['analysis'] += '\n\n**观察面**　' + escape(str(a['current'].get('view_angle','未报告'))) + ' → ' + escape(str(a['target'].get('view_angle','未报告')))
                if 'view_match' in a:
                    view['analysis'] += '　·　' + labels.get(str(a['view_match']), '待核验')
                    view['analysis'] += '\n\n' + escape(str(a.get('evidence',''))) + '　' + escape(str(a.get('effect','')))
                else:
                    view['analysis'] += '　·　Basic只验收二维构图'
                view['notes'].append(f"**第{state['iterations']}轮模型判断** · " + view['analysis'].split('**观察面**')[-1])
            elif event == 'decision':
                row = update['fields']['decision']
                view['notes'].append("**验收** · 观察面" + ('不要求' if not row['view_required'] else '通过' if row['view_ok'] else '未通过')
                    + '　·　二维构图' + ('通过' if row['framed'] else '未通过'))
                if row['proposed_degrees']:
                    view['notes'].append(f"模型建议 orbit {row['proposed_degrees']:+g}°，等待动作校验。")
            elif event == 'local_progress':
                view['notes'].append(update['fields']['note'])
        view['status'] = ('已停止 · '+state.get('stop_reason', '') if state['status']=='STOPPED' else '摄影中')+' · '+scope
        if state['status'] == 'STOPPED':
            reason = state['stop_reason']
            detail = stop_detail(state)
            error = '; '.join(e.get('message','') for e in state.get('errors', []))
            view['final'] = view['current']
            view['summary'] = (f"### 任务结果\n{detail}\n\n**停止原因：** `{reason}`　 ·　 **动作尝试：** {state['iterations']}次"
                               f"\n\n**运行编号：** `{state.get('run_id', job.output.name)}`\n\n{error}"
                               '\n\n'+scope+'；像素相似度不是摄影质量评分，构图进入容差也不等于严格质量达标。'
                               + ('任务结束保留最后确认机位，不隐式复位。' if live else ''))
    view['busy'] = not job.done.is_set()
    if job.cancel.is_set():
        view['control_note'] = '停止已完成，可重置或开始新任务。' if job.done.is_set() else '已请求停止，正在等待安全边界。'
    if job.done.is_set():
        result = job.output/'result.json'
        view['result'] = str(result) if result.exists() else None
    return view


