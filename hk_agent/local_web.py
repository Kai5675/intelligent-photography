"""Loopback-only Gradio front end for the same local runner as the CLI."""
import argparse
import base64
from functools import lru_cache
from html import escape
from . import photo_movie as movies
from .photo_display import describe as describe_action, executed, outcome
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
    present(v, state)
    if not v['busy'] and 'movie_note' not in v:
        try:
            v['movie_plan'] = movies.live_plan(job.output)
            v['movie_note'] = '可按实际执行轨迹生成。'
        except (OSError, ValueError, KeyError, TypeError, SystemExit, RuntimeError):
            v['movie_note'] = '缺少可核验的完整运动轨迹，无法生成视频。'
    return v


def present(v, state):
    groups = executed(state)
    # Keep earlier receipts when a terminal transport error contains only its reason.
    labels = v.setdefault('labels', {})
    for cid, actions in groups.items():
        labels[cid] = [describe_action(a) for a in actions]
    reason = state.get('stop_reason')
    v['headline'] = outcome(reason,bool(labels)) if reason else '摄影中'
    if reason and reason != 'USER_STOPPED':
        v['control_note'] = '本次运行记录已保留。'
    lines = [f"第{i}轮　"+'　→　'.join(labels[cid]) for i,cid in enumerate(v['captures']) if cid in labels]
    v['guide'] = ('**实际完成**\n\n'+'\n\n'.join(lines)) if lines else '尚无已确认的摄影动作。'
    if not reason:
        rows = state.get('actions') or []
        decision = (state.get('decisions') or [{}])[-1]
        if rows and not rows[-1].get('after') and rows[-1].get('validation',{}).get('ok'):
            v['guide'] = '**校验通过 · 等待执行回图**　'+describe_action(rows[-1]['action'])+'\n\n'+v['guide']
        elif decision.get('action') and decision.get('capture_id') == (state.get('current') or {}).get('capture_id'):
            v['guide'] = '**待校验的动作**　'+describe_action(decision['action'])+'\n\n'+v['guide']
        if decision.get('proposed_degrees') and decision.get('capture_id') == (state.get('current') or {}).get('capture_id'):
            v['guide'] += '\n\n模型建议　'+describe_action({'name':'orbit','value':decision['proposed_degrees']})


@lru_cache(maxsize=24)
def inline_photo(filename):
    return 'data:image/png;base64,'+base64.b64encode(Path(filename).read_bytes()).decode('ascii')


def timeline_html(v):
    cards = []
    for i,(cid,(path,_)) in enumerate(zip(v['captures'],v['history'])):
        labels = v.get('labels',{}).get(cid, ['初始机位' if not i else '等待执行回执'])
        caption = '　→　'.join(escape(s) for s in labels)
        title = '初始照片' if not i else f'第{i}轮'
        cards.append(f'<figure><details><summary aria-label="放大或收起{title}"><img src="{inline_photo(path)}" alt="{title}"></summary></details><figcaption><b>{title}</b><br>{caption}</figcaption></figure>')
    return '<div class="filmstrip">'+''.join(cards)+'</div>' if cards else '<p>尚无摄影照片。</p>'


LOCAL_CSS = """
#guide {background:#edf7f5;border-left:4px solid #087c74;border-radius:8px;padding:15px 20px}
#timeline .filmstrip {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr));gap:16px}
#timeline figure {margin:0;overflow:hidden;border:1px solid #d7e2e6;border-radius:12px;background:white}
#timeline figcaption {padding:10px 14px;color:#243b4a}
#timeline summary {list-style:none;cursor:zoom-in}
#timeline img {display:block;width:100%;height:auto;object-fit:contain}
#timeline details[open] summary {position:fixed;inset:0;z-index:9999;display:grid;place-items:center;background:#0c2234ed;cursor:zoom-out}
#timeline details[open] img {max-width:94vw;max-height:90vh}
"""



def create_app(controller, case, strategy, mode):
    from .demo import gr
    if strategy != 'semantic-lite':
        raise ValueError('本地网页仅开放Semantic-Lite策略。')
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
        gr.Markdown('# HK · 智能摄影\n本地实时摄影　/　Semantic-Lite × Blender',elem_id='hero')
        with gr.Row():
            scene = gr.Dropdown([(v,k) for k,v in CASES.items()],value=case,label='场景与预设目标',elem_id='scene')
            task = gr.Radio(options(case,strategy),value=mode,label='摄影任务',elem_id='task')
        with gr.Accordion('更换目标照片',open=False):
            upload = gr.File(type='binary',file_types=['.png','.jpg','.jpeg'],label='同场景、同尺寸的目标照片（≤10MB）',elem_id='upload')
            confirm = gr.Checkbox(value=False,label='确认上传图来自同一场景、相同主体及焦距，且符合所选摄影任务。')
        with gr.Row():
            start = gr.Button('开始摄影',variant='primary',elem_id='start-task')
            stop = gr.Button('停止任务',interactive=False,elem_id='stop-task')
            reset = gr.Button('重置界面',elem_id='reset-task')
        status = gr.Markdown('**就绪 · 等待开始**',elem_id='status')
        note = gr.Markdown('开始摄影将渲染并向模型发送当前照片和目标照片。',elem_id='notice')
        with gr.Row(equal_height=True):
            initial = gr.Image(label='初始照片',interactive=False,height=250)
            current = gr.Image(label='当前 / 实际最终照片',interactive=False,height=250,elem_id='current')
            target = gr.Image(value=preset,label='目标照片',interactive=False,height=250,elem_id='target')
        gr.Markdown('### 摄影动作')
        guide = gr.Markdown('等待第一张照片。',elem_id='guide')
        gr.Markdown('### 运镜视频')
        movie_note = gr.Markdown('完成摄影后，可根据已执行的动作轨迹连续重建视频。')
        generate = gr.Button('生成运镜视频',interactive=False)
        movie = gr.Video(label='运镜视频 · 可播放或下载',interactive=False,visible=False,buttons=['download'])
        gr.Markdown('### 逐轮摄影照片')
        gallery = gr.HTML('<p>尚无摄影照片。</p>',elem_id='timeline')
        with gr.Accordion('技术详情 · 模型判断、校验、误差与成本',open=False):
            detail = gr.Markdown(info,elem_id='detail')
            budget = gr.Markdown('尚未消耗预算。',elem_id='budget')
            analysis = gr.Markdown('等待模型判断。',elem_id='vision')
            metrics = gr.Markdown('等待构图测量。',elem_id='metrics')
            notes = gr.Markdown('尚未开始。',elem_id='process-notes')
            summary = gr.Markdown('任务结束后显示详细停止原因。',elem_id='task-result')
            table = gr.Dataframe(headers=['轮次','已执行动作','水平误差','垂直误差','高度占比误差','像素相似度'],interactive=False)
            download = gr.File(label='结构化任务记录 JSON',interactive=False)
        timer = gr.Timer(.5)

        controls = [scene,task,upload,confirm]
        outputs = [view,current,status,note,budget,analysis,metrics,notes,initial,summary,download,gallery,table,
                   guide,generate,movie_note,movie,start,stop,reset,*controls]
        def render(v):
            active = v['busy']
            enabled = gr.update(interactive=not active)
            plan = v.get('movie_plan')
            msg, path = movies.status(plan) if plan else (v.get('movie_note','完成摄影后可生成视频。'),None)
            return [v,v['current'],f"**{v.get('headline',v['status'])}**　 ·　第{v['round']}轮",v['control_note'],v['budgets'],
                    v['analysis'],v['metrics'],'\n\n'.join(v['notes']) or '尚未开始。',v['history'][0][0] if v['history'] else None,v['summary'],
                    v['result'],timeline_html(v),v['rows'],v.get('guide','等待执行记录。'),
                    gr.update(interactive=bool(plan and not path and movies.available() and not msg.startswith('生成中'))),
                    msg,gr.update(value=str(path) if path else None,visible=bool(path)),
                    enabled,gr.update(interactive=active),enabled,*[gr.update(interactive=not active) for _ in controls]]


        def begin(owner,c,m,data,ok):
            try:
                job, ref = controller.start_local(owner,c,strategy,m,data,ok)
            except AgentFault as exc:
                return [str(exc) if x is note else gr.skip() for x in outputs]+[gr.skip()]
            v = blank()
            v.update(busy=True,started=True,status='启动本机Blender',job_id=job.output.name,
                     summary='等待真实回图。')
            return render(v)+[Image.open(BytesIO(normalize(data,ready(c)[0]['size']))) if data else str(ref)]

        def poll(owner,v):
            job = controller.jobs.get(owner)
            if not job or v.get('job_id') != job.output.name:
                return [gr.skip() for _ in outputs]
            if not v['busy']:
                plan = v.get('movie_plan')
                if plan:
                    msg, path = movies.status(plan)
                    if msg != v.get('last_movie_status'):
                        v = dict(v,last_movie_status=msg)
                        return render(v)
                return [gr.skip() for _ in outputs]
            if job.updates.empty() and not job.done.is_set():
                elapsed = int(time.monotonic() - job.started_at)
                return [f"**{v.get('headline','摄影中')}**　 ·　第{v['round']}轮　 ·　{elapsed} 秒" if out is status
                        else gr.skip() for out in outputs]
            return render(snapshot(v,job))

        def change(owner,c):
            s = strategy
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
        scene.input(change,[session,scene],[*outputs,target,detail],**events)
        reset.click(change,[session,scene],[*outputs,target,detail],**events)
        upload.change(preview,[scene,upload],[target,confirm],**events)
        def make_movie(owner,v):
            job = controller.jobs.get(owner)
            if not job or job.output.name != v.get('job_id') or v['busy'] or not v.get('movie_plan'):
                return '没有已结束且具备有效轨迹的任务。'
            return movies.generate(v['movie_plan'])
        generate.click(make_movie,[session,view],movie_note,**events)
        timer.tick(poll,[session,view],outputs,show_progress='hidden',**events)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--case',choices=CASES,default='ab')
    parser.add_argument('--strategy',choices=['semantic-lite'],default='semantic-lite')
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
                   css=CSS+LOCAL_CSS,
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
