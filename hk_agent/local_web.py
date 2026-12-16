"""Loopback-only Gradio front end for the same local runner as the CLI."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid
import webbrowser

from PIL import Image, ImageOps
from .adapters import ROOT
from .core import AgentFault
from .demo_live import CameraLease, check_model_configuration
from .demo_service import DemoAgent, DemoController, DemoJob, empty_view, consume
from .semantic import SemanticAgent
from scripts.semantic_lite import daily_inputs, local_mode, run

CASES = {'ab':'Waterspeed  ·  A → B', 'ba':'Waterspeed  ·  B → A', 'vase':'白陶静物  ·  窗边'}
TASKS = {'composition_only':'调整构图', 'keep_view':'保持观察面', 'match_view':'匹配观察面'}
OUTPUT = ROOT/'runs/local'


def choices(case, strategy):
    return list(dict.fromkeys([local_mode(strategy, case, None), 'composition_only']))


def ready(case):
    try:
        task, scene, target, _ = daily_inputs(case)
        with Image.open(target) as im:
            if list(im.size) != task['size'] or im.format != 'PNG':
                raise ValueError('reference')
            im.verify()
        if scene.get('orbit') and (not scene.get('anchor') or not scene['orbit'].get('anchor_id')):
            raise ValueError('anchor')
        return task, target
    except (SystemExit, OSError, KeyError, TypeError, ValueError, AgentFault) as exc:
        raise AgentFault('LOCAL_ASSETS', '请检查场景包 local-scenes.zip 是否解压到项目根目录，参考图及配置需与当前版本一致。') from exc


def normalize(data, size):
    if not data or len(data) > 10 * 1024 * 1024:
        raise AgentFault('INVALID_TARGET','请选择10MB以内的PNG或JPEG图片。')
    try:
        with Image.open(BytesIO(data), formats=['PNG','JPEG']) as im:
            if list(im.size) != size or getattr(im,'n_frames',1) != 1:
                raise ValueError()
            clean = ImageOps.exif_transpose(im).convert('RGB')
            if list(clean.size) != size:
                raise ValueError()
            clean.info.clear()
            output = BytesIO()
            clean.save(output, format='PNG')
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AgentFault('INVALID_TARGET', f'目标须为单张 {size[0]}×{size[1]} PNG/JPEG，不自动裁剪或缩放。') from exc


class LocalAgent(DemoAgent):
    def log(self, event, **fields):
        self.state.update(mode='live', backend='local', local_budget=self.job.meter.snapshot())
        super().log(event, **fields)

    def on_local_event(self, name, data):
        if name == 'commercial_api_response':
            self.log('api_response', **{k:data.get(k) for k in ('request_number','seconds','model','usage','http_status')})
        elif name == 'web_send':
            self.log('api_request_reserved', request_number=data['request_number'])
        elif name == 'operation':
            self.log('local_progress', note='Blender 正在渲染新图。' if data['request']=='render' else '正在设置机位并回读位姿。')


class LocalSemantic(LocalAgent, SemanticAgent):
    """DemoAgent observes the same shared methods; SemanticAgent owns run/decide."""


class LocalController(DemoController):
    def start_local(self, owner, case, strategy, mode, data, confirmed):
        if case not in CASES or strategy not in ('basic','semantic-lite') or mode not in choices(case,strategy):
            raise AgentFault('INVALID_INPUT','请重新选择受支持的场景、策略和任务。')
        task, target = ready(case)
        if data is not None:
            if confirmed is not True:
                raise AgentFault('TARGET_CONFIRMATION_REQUIRED','请先确认上传图与场景、主体及任务相符。')
            data = normalize(data, task['size'])
        check_model_configuration()
        if not Path(os.environ.get('HK_BLENDER_EXE','')).is_file():
            raise AgentFault('NO_BLENDER','请用启动摄影.cmd启动，并检查本地Blender配置。')
        with self.lock:
            if not self.accepting_tasks or self.active is not None:
                raise AgentFault('DEMO_BUSY','已有摄影任务或服务正在关闭，请等待。')
            stamp = time.strftime('%Y%m%d-%H%M%S')
            job = DemoJob(owner, self.output_root/f'{stamp}-{case}-{strategy}-{uuid.uuid4().hex[:10]}',mode='live')
            args = argparse.Namespace(case=case, strategy=strategy, mode=mode, live=False, local=True, inspect=False)
            job.started_at = time.monotonic()
            job.thread = threading.Thread(target=self._worker, args=(job,args,data), daemon=False)
            self.active = self.jobs[owner] = job
            try:
                job.thread.start()
            except Exception:
                self.active = None
                self.jobs.pop(owner, None)
                raise
        return job, target

    def _worker(self, job, args, data):
        try:
            state = run(args, job=job, uploaded=data, bridge={False:LocalAgent, True:LocalSemantic})
            job.updates.put(dict(event='finished', fields={}, state=state))
        except (Exception, SystemExit) as exc:
            reason = getattr(exc,'reason','LOCAL_RUN_FAILED')
            state = dict(status='STOPPED',mode='live',backend='local',stop_reason=reason,iterations=0,
                         current=None,errors=[dict(message='本地任务异常，请检查场景、授权及运行记录。')],
                         error_type=type(exc).__name__)
            job.updates.put(dict(event='stop', fields={}, state=state))
            job.output.mkdir(parents=True,exist_ok=True)
            (job.output/'web_error.json').write_text(json.dumps(state),encoding='utf8')
        finally:
            job.finished_at = time.monotonic()
            with self.lock:
                self.active = None
                job.done.set()


def snapshot(view, job):
    v = consume(view,job)
    state = job.latest
    if state.get('local_budget'):
        b = state['local_budget']
        counts = [f"{name} {b['used'][key]} / {b['limits'][key]}" for name,key in
                  [('动作','actions'), ('渲染','renders')]]
        api = b['used']['actual_network_sends']
        usage = [(row.get('usage') or {}).get('total_tokens') for row in state.get('api_statistics',[])]
        tokens = str(sum(usage)) if len(usage)==api and all(type(n) is int for n in usage) else '待回报'
        elapsed = state.get('elapsed_seconds',getattr(job,'finished_at',time.monotonic()) - job.started_at)
        v['budgets'] = '　 ·　 '.join([f"API {api} / {b['limits']['send_attempts']}",f'Token {tokens}',*counts,f'{elapsed:.1f} 秒'])
    if job.done.is_set() and job.updates.empty():
        v['busy'] = False
        path = job.output/('web_error.json' if (job.output/'web_error.json').exists() else 'native/result.json')
        if path.is_file():
            v['result'] = str(path)
    else:
        v['busy'] = True
    return v


def create_app(controller, case, strategy, mode):
    from .demo import gr
    def options(c,s):
        return [(TASKS[m],m) for m in choices(c,s)]

    def describe(c,s):
        task, target = ready(c)
        cap = 5 if s=='basic' else 6
        w,h = task['size']
        return str(target), (f"**{task['visual_subject']}**　 ·　{w} × {h}　 ·　{task['initial_camera']['lens_mm']:g} mm"
            f"　 ·　上限 {cap} 次发送 / {cap-1} 次动作 / {cap} 次渲染")

    def blank():
        v = empty_view(mode='live')
        v.update(current=None,target=None,status='就绪 · 等待开始',control_note='停止会等待在途请求或动作结束。重置仅清空界面。')
        return v

    preset, info = describe(case,strategy)
    with gr.Blocks(title='HK · 本地实时摄影',analytics_enabled=False) as app:
        session = gr.State(value=lambda:uuid.uuid4().hex)
        view = gr.State(value=blank())
        gr.Markdown('# HK · 本地实时摄影\nBlender　 /　 Qwen4-Max　 ·　 每次只执行一步，依据新图继续判断。',elem_id='hero')
        with gr.Row():
            scene = gr.Dropdown([(v,k) for k,v in CASES.items()],value=case,label='场景与预设目标',elem_id='scene')
            policy = gr.Radio([('Semantic-Lite','semantic-lite'),('Basic','basic')],value=strategy,label='决策策略',elem_id='strategy')
            task = gr.Radio(options(case,strategy),value=mode,label='摄影任务',elem_id='task')
        detail = gr.Markdown(info,elem_id='detail')
        status = gr.Markdown('**就绪 · 等待开始**',elem_id='status')
        with gr.Row(equal_height=True):
            current = gr.Image(label='当前画面 · 本次实际渲染',interactive=False,height=315,elem_id='current')
            target = gr.Image(value=preset,label='目标图片 · 预设或上传',interactive=False,height=315,elem_id='target')
        with gr.Accordion('更换目标图片 · 可选',open=False):
            upload = gr.File(type='binary',file_types=['.png','.jpg','.jpeg'],label='同场景、同尺寸 PNG / JPEG（≤10MB），移除后使用预设',elem_id='upload')
            confirm = gr.Checkbox(value=False,label='确认上传图来自同一场景、相同主体及焦距，且符合所选观察面任务。')
        with gr.Row():
            start = gr.Button('开始摄影',variant='primary',elem_id='start-task')
            stop = gr.Button('停止任务',interactive=False,elem_id='stop-task')
            reset = gr.Button('重置界面',elem_id='reset-task')
        note = gr.Markdown('点击开始将渲染并向模型发送当前图与目标图，产生实际费用。',elem_id='notice')
        budget = gr.Markdown('尚未消耗预算。',elem_id='budget')
        metrics = gr.Markdown('等待构图测量。',elem_id='metrics')
        with gr.Row():
            with gr.Column(scale=3):
                gr.Markdown('### 视觉判断与摄影过程')
                analysis = gr.Markdown('等待本轮模型判断。',elem_id='vision')
                notes = gr.Markdown('尚未开始。',elem_id='process-notes')
            with gr.Column(scale=2):
                final = gr.Image(label='最终实际机位 · 有效回图',interactive=False,height=235,elem_id='final')
                summary = gr.Markdown('任务结束后显示停止原因。',elem_id='task-result')
                download = gr.File(label='结构化任务记录 JSON',interactive=False)
        gallery = gr.Gallery(label='逐轮摄影历史',columns=4,rows=1,fit_columns=False,height=260,object_fit='contain',interactive=False)
        table = gr.Dataframe(headers=['轮次','已执行动作','水平误差','垂直误差','高度占比误差','像素相似度'],interactive=False)
        gr.Markdown('构图误差来自模型测量。观察面匹配不能保证完整三维机位一致。像素相似度仅供参考。')
        timer = gr.Timer(.5)

        controls = [scene,policy,task,upload,confirm]
        outputs = [view,current,status,note,budget,analysis,metrics,notes,final,summary,download,gallery,table,
                   start,stop,reset,*controls]
        def render(v):
            active = v['busy']
            enabled = gr.update(interactive=not active)
            return [v,v['current'],f"**{v['status']}**　 ·　第{v['round']}轮",v['control_note'],v['budgets'],
                    v['analysis'],v['metrics'],'\n\n'.join(v['notes']) or '尚未开始。',v['final'],v['summary'],
                    v['result'],v['history'],v['rows'],enabled,gr.update(interactive=active),enabled,
                    *[gr.update(interactive=not active) for _ in controls]]

        def begin(owner,c,s,m,data,ok):
            try:
                job, ref = controller.start_local(owner,c,s,m,data,ok)
            except AgentFault as exc:
                return [str(exc) if x is note else gr.skip() for x in outputs]+[gr.skip()]
            v = blank()
            v.update(busy=True,started=True,status='启动本机Blender',job_id=job.output.name,
                     summary='等待真实回图。')
            return render(v)+[Image.open(BytesIO(normalize(data,ready(c)[0]['size']))) if data else str(ref)]

        def poll(owner,v):
            job = controller.jobs.get(owner)
            if not job or v.get('job_id') != job.output.name or not v['busy']:
                return [gr.skip() for _ in outputs]
            if job.updates.empty() and not job.done.is_set():
                elapsed = int(time.monotonic() - job.started_at)
                return [f"**{v['status']}**　 ·　第{v['round']}轮　 ·　{elapsed} 秒" if out is status
                        else gr.skip() for out in outputs]
            return render(snapshot(v,job))

        def change(owner,c,s):
            try:
                controller.reset(owner)
                ref, text = describe(c,s)
            except AgentFault as exc:
                raise gr.Error(str(exc)) from None
            result = render(blank())
            result[-3:] = [gr.update(choices=options(c,s),value=choices(c,s)[0],interactive=True),
                           gr.update(value=None,interactive=True),gr.update(value=False,interactive=True)]
            return result+[ref,text]

        def preview(c,data):
            try:
                task_data, ref = ready(c)
                return (Image.open(BytesIO(normalize(data,task_data['size']))) if data else str(ref)),False
            except AgentFault as exc:
                raise gr.Error(str(exc)) from None

        events = dict(queue=False,api_name=False)
        start.click(begin,[session,*controls],[*outputs,target],**events)
        stop.click(controller.stop,session,note,**events)
        for widget in (scene,policy):
            widget.input(change,[session,scene,policy],[*outputs,target,detail],**events)
        reset.click(change,[session,scene,policy],[*outputs,target,detail],**events)
        upload.change(preview,[scene,upload],[target,confirm],**events)
        timer.tick(poll,[session,view],outputs,show_progress='hidden',**events)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--case',choices=CASES,default='ab')
    parser.add_argument('--strategy',choices=['basic','semantic-lite'],default='semantic-lite')
    parser.add_argument('--mode',choices=TASKS)
    parser.add_argument('--no-browser',action='store_true')
    args = parser.parse_args()
    mode = local_mode(args.strategy,args.case,args.mode)
    runtime = ROOT/'tools/runtime'
    try:
        lock = CameraLease(runtime/'local-web.lock')
    except AgentFault:
        raise SystemExit('本项目的本地网页已启动，请使用原窗口显示的地址。') from None
    app = None
    controller = LocalController(output_root=OUTPUT)
    try:
        from .demo import CSS, gr
        ports = json.loads((ROOT/'configs/web.json').read_text())['local']
        for port in range(ports[0],ports[1]+1):
            try:
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1',port))
                    break
            except OSError:
                continue
        else:
            raise SystemExit('本地网页端口已占用，请检查 configs/web.json。')
        app = create_app(controller,args.case,args.strategy,mode)
        app.launch(server_name='127.0.0.1',server_port=port,share=False,prevent_thread_lock=True,
                   max_file_size='10mb',footer_links=[],mcp_server=False,enable_monitoring=False,
                   css=CSS+' #budget {font-weight:600;color:#0c766a} #process-notes {max-height:480px}',
                   theme=gr.themes.Soft(primary_hue='teal',neutral_hue='slate',
                       font=['Microsoft YaHei','Segoe UI','sans-serif']))
        url = f'http://127.0.0.1:{port}'
        print('LOCAL_WEB_READY',url,' · Ctrl+C 安全关闭',flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        while True:
            time.sleep(.5)
    except KeyboardInterrupt:
        print('等待本地摄影安全停止。')
    finally:
        controller.begin_shutdown()
        while controller.lifecycle_status()['busy']:
            time.sleep(.2)
        if app:
            app.close()
        lock.close()


if __name__ == '__main__':
    main()
