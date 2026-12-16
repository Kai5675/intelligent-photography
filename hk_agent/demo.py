"""Standalone photography Demo; default Mock, Live requires explicit startup grants."""

import argparse
import json
import os
import uuid
import hashlib
import hmac
import time
from pathlib import Path
from fastapi import Request, HTTPException

# Prevent Gradio telemetry/version pings. Only a loopback HTTP server is needed.
os.environ['GRADIO_ANALYTICS_ENABLED'] = 'False'

import gradio as gr

from .adapters import ROOT
from .core import AgentFault
from .demo_service import DEFINITION, NOTICE, LIVE_NOTICE, PRESETS, DemoController, consume, empty_view, preset
from .demo_live import LivePolicy

CSS = """
.gradio-container {max-width:1320px!important; margin:auto; background:#f5f6f8!important;}
#hero {padding:24px 28px!important; background:#142838; color:#fff; border-radius:16px; margin-bottom:8px;}
#hero h1 {color:#fff!important; font-size:30px!important; letter-spacing:1px;}
#hero p {color:#c9d9e5!important;}
#status {padding:12px 18px; border:1px solid #cddce7; border-radius:12px; background:#eef4f8;}
#metrics {font-variant-numeric:tabular-nums;}
#process-notes {max-height:420px; overflow-y:auto; padding:12px; background:#fff; border-radius:12px;}
footer {display:none!important;}
"""


def create_app(controller=None):
    controller = controller or DemoController()
    with gr.Blocks(title='HK · 智能摄影', analytics_enabled=False) as app:
        session = gr.State(value=lambda:uuid.uuid4().hex)
        view = gr.State(value=empty_view())
        gr.Markdown('# HK · 智能摄影\n从目标构图出发，观察Agent如何分析、行动与调整。', elem_id='hero')
        gr.Markdown('**'+NOTICE+'**。Mock固定步长/旧容差，Live使用v3.3r2自适应控制。Scripted未开放。')
        gr.Markdown('**'+LIVE_NOTICE+'**' if controller.live_policy.enabled else '本进程未授权Live，网页不能自行开启API或远程动作。')
        if controller.evidence_scope == 'offline_fixture':
            gr.Markdown('**离线界面验收：全部API、服务器及SFTP响应为模拟依赖；展示图片不是本轮真实渲染成果。**')
        with gr.Row():
            scene = gr.Dropdown(['HK彩色几何体 · 独立测试场景'], value='HK彩色几何体 · 独立测试场景', label='场景', scale=1)
            mode = gr.Dropdown([('Mock · 历史回放','mock')]+([('Live · 真实摄影','live')] if controller.live_policy.enabled else []),
                               value='mock', label='运行模式', scale=1)
            task = gr.Dropdown([(v['label'], k) for k,v in PRESETS.items()], value='horizontal', label='摄影任务', scale=2)
        status = gr.Markdown('**待开始 · 模拟运行**　 ·　 第0轮', elem_id='status')
        with gr.Row(equal_height=True):
            current = gr.Image(value=preset('horizontal')['initial'], label='最新有效图片 · Mock为历史回放 / Live为本次取图', interactive=False, height=360, buttons=['fullscreen','download'])
            target = gr.Image(value=preset('horizontal')['target'], label='目标图片', interactive=False, height=360, buttons=['fullscreen','download'])
        with gr.Row():
            subject = gr.Textbox(value='red_cube', label='摄影主体', info='当前测试场景仅支持红色立方体red_cube。', scale=1)
            description = gr.Textbox(value=preset('horizontal')['description'], label='任务说明', scale=3,
                info='文字仅留档；Basic控制指标由下方需求选择决定，保持已验收双图Prompt不变。')
        with gr.Row():
            requirements = gr.CheckboxGroup([('主体位置','center'),('主体大小','height_ratio')],
                                            value=['center','height_ratio'], label='构图需求')
            upload = gr.File(label='上传目标图片（可选，512×512 PNG/JPEG）', file_types=['.png','.jpg','.jpeg'], type='filepath')
        confirmed = gr.Checkbox(label='上传目标来自当前HK几何体场景，主体为同一个红色立方体（Live上传必选）', value=False)
        with gr.Row():
            start = gr.Button('开始摄影', variant='primary', elem_id='start-task')
            stop = gr.Button('停止任务', interactive=False, elem_id='stop-task')
            reset = gr.Button('重置界面', elem_id='reset-task')
        control_note = gr.Markdown('重置只清空界面，不删除运行记录。')
        with gr.Accordion('运行参数与限制', open=False):
            gr.Markdown('回放帧由所选任务预先固定，与上传目标独立；它不模拟三维成像。更换目标不保证可达，'
                        '图片不合格或主体不可识别时会明确停止。最大动作数与无改善停止由原Agent执行。')
            limit = gr.Slider(0, 6, value=4, step=1, label='最多摄影动作数（Live不能超过启动授权）')
            delay = gr.Slider(0, 2, value=.65, step=.05, label='每轮回放等待（秒，仅便于观察）')
            api_limit = gr.Slider(1, 5, value=controller.live_policy.api_budget or 1, step=1,
                                  label='Live API请求上限（Mock忽略；不超过启动授权）')
            gr.Markdown('Live每任务渲染上限=动作上限+1；API额度不足以完成下一动作反馈时提前停止。'
                        '开始Live会真实复位并渲染；停止等待在途操作结束，不立即撤回。结束不自动复位。')
        budgets = gr.Markdown('尚未消耗任务预算。')
        analysis = gr.Markdown('等待本轮构图分析。')
        metrics = gr.Markdown('等待Agent分析当前图与目标图。', elem_id='metrics')
        with gr.Row():
            with gr.Column(scale=3):
                gr.Markdown('### 摄影过程')
                notes = gr.Markdown('尚未开始。', elem_id='process-notes')
            with gr.Column(scale=2):
                final = gr.Image(label='最终有效结果 · 取图失败时留空', interactive=False, height=220, buttons=['fullscreen','download'])
                best = gr.Image(label='历史最优 · 按像素相似度选择', interactive=False, height=270, buttons=['fullscreen','download'])
                summary = gr.Markdown('请选择任务后开始摄影。', elem_id='task-result')
                download = gr.File(label='下载结构化任务结果', interactive=False)
        gallery = gr.Gallery(label='摄影历史 · 每张标注来源与轮次', columns=4, height=235, object_fit='contain')
        table = gr.Dataframe(headers=['轮次','摄影动作','水平误差','垂直误差','高度占比误差','像素相似度'],
                             datatype=['number','str','number','number','number','number'], interactive=False, label='逐轮指标')
        gr.Markdown('Mock由OpenCV测量历史图；Live由VLM分析本次取图，目标上传检查不参与摄影决策。'
                    '相似度来自像素MAE，不是摄影美学评分；进入控制容差不等于严格质量达标。')
        timer = gr.Timer(.25)
        controls = [scene, task, mode, subject, description, requirements, upload, confirmed, limit, delay, api_limit]
        outputs = [view,current,target,status,metrics,notes,best,summary,download,gallery,table,start,stop,reset,control_note,
                   final,budgets,analysis]+controls

        def render(v, key=None):
            return [v, v['current'], v['target'], f"**{v['status']}**　 ·　 第{v['round']}轮", v['metrics'],
                    '\n\n'.join(v['notes']) or '尚未开始。', v['best'], v['summary'], v['result'],
                    v['history'], v['rows'], gr.update(interactive=not v['busy']),
                    gr.update(interactive=v['busy']), gr.update(interactive=not v['busy']),v['control_note'],
                    v['final'], v['budgets'], v['analysis']] + [gr.update(interactive=not v['busy'], **({'value':preset(key)['description']} if key and c is description else {'value':None} if key and c is upload else {'value':False} if key and c is confirmed else {})) for c in controls]

        def begin(owner, key, file, name, text, needs, cap, seconds, selected_mode, api_cap, target_ok):
            try:
                cap = int(cap) if type(cap) is float and cap.is_integer() else cap
                api_cap = int(api_cap) if type(api_cap) is float and api_cap.is_integer() else api_cap
                controller.start(owner,key,file,name,text,needs,cap,seconds, mode=selected_mode,
                                 api_budget=api_cap, target_confirmed=target_ok)
            except AgentFault as e:
                return [str(e) if c is control_note else gr.skip() for c in outputs]
            v = empty_view(key, selected_mode)
            v.update(current=None, busy=True, started=True, status='正在初始化 · '+selected_mode, summary='任务正在运行。')
            if file:
                v['target'] = str(file)
            return render(v)

        def poll(owner, v):
            job = controller.jobs.get(owner)
            if job is None or not v['started'] or (job.done.is_set() and job.updates.empty() and not v['busy']):
                return [gr.skip() for _ in outputs]
            return render(consume(v, job))

        def change_task(owner, key, selected_mode):
            if controller.active is not None:
                raise gr.Error('任务运行中不能切换；请先停止并等待结束。')
            if selected_mode == 'live' and key not in ('same','horizontal','combined'):
                key = 'horizontal'
            v = empty_view(key, selected_mode)
            updates = render(v, key)
            choices = [('基准构图（A）','same'),('大幅水平目标（D）','horizontal'),('位置与大小目标（C）','combined')] if selected_mode=='live' else [(v['label'],k) for k,v in PRESETS.items()]
            updates[outputs.index(task)] = gr.update(choices=choices, value=key, interactive=True)
            if selected_mode == 'live':
                updates[outputs.index(limit)] = gr.update(value=0 if key=='same' else controller.live_policy.max_iterations, interactive=True)
            return updates

        def reset_view(owner, key, selected_mode):
            try:
                controller.reset(owner)
            except AgentFault as e:
                raise gr.Error(str(e)) from None
            return render(empty_view(key, selected_mode), key)

        def preview_upload(owner, file, key):
            if controller.active is not None:
                raise gr.Error('任务运行中不能更换目标。')
            return file or preset(key)['target']

        start.click(begin, [session,task,upload,subject,description,requirements,limit,delay,mode,api_limit,confirmed], outputs,
                    queue=False, api_name=False)
        stop.click(controller.stop, session, control_note, queue=False, api_name=False)
        reset.click(reset_view, [session,task,mode], outputs, queue=False, api_name=False)
        task.change(change_task, [session,task,mode], outputs, queue=False, api_name=False)
        mode.change(change_task, [session,task,mode], outputs, queue=False, api_name=False)
        upload.change(preview_upload, [session,upload,task], target, queue=False, api_name=False)
        timer.tick(poll, [session,view], outputs, queue=False, api_name=False, show_progress='hidden')
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=json.loads((ROOT/'configs/web.json').read_text())['remote'][0])
    parser.add_argument('--managed-lifecycle', action='store_true', help='Local launcher lifecycle; requires an inherited control token')
    parser.add_argument('--allow-api', action='store_true')
    parser.add_argument('--allow-remote', action='store_true')
    parser.add_argument('--allow-live-vlm', action='store_true')
    parser.add_argument('--api-budget', type=int, default=0)
    parser.add_argument('--live-action-cap', type=int, default=0)
    parser.add_argument('--max-iterations', type=int, default=0)
    parser.add_argument('--config', type=Path, default=ROOT/'configs/rehearsal.json')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be between 1024 and 65535')
    policy = LivePolicy(args.allow_api,args.allow_remote,args.allow_live_vlm,args.api_budget,
                        args.live_action_cap,args.max_iterations,args.config)
    if args.allow_api or args.allow_remote or args.allow_live_vlm:
        try:
            policy.validate()
        except AgentFault as error:
            parser.error(str(error))
    token = os.environ.pop('HK_DEMO_CONTROL_TOKEN', '')
    if args.managed_lifecycle and not token:
        parser.error('Managed lifecycle requires a parent-provided control token')
    controller = DemoController(live_policy=policy)
    if args.managed_lifecycle:
        controller.accepting_tasks = False
    app = create_app(controller)
    app.launch(server_name='127.0.0.1', server_port=args.port, share=False,
        css=CSS, theme=gr.themes.Soft(primary_hue='teal', neutral_hue='slate',
            font=['Microsoft YaHei','Segoe UI','sans-serif']),
        allowed_paths=[str(ROOT/'test-results')], max_file_size='10mb',
        footer_links=[], mcp_server=False, enable_monitoring=False,
        prevent_thread_lock=args.managed_lifecycle)
    if args.managed_lifecycle:
        install_lifecycle(app.app, controller, token)
        controller.accepting_tasks = True
        while True:
            try:
                time.sleep(.5)
            except KeyboardInterrupt:
                controller.begin_shutdown()
                if controller.lifecycle_status()['busy']:
                    print('STOP_DEFERRED: task still running; use the launcher stop command after it finishes.',flush=True)
                else:
                    app.close()
                    break


def install_lifecycle(server, controller, token):
    """Only enabled by the managed entry; never exposes model/SSH credentials."""
    project_id = hashlib.sha256(str(ROOT.resolve()).lower().encode()).hexdigest()
    def status():
        policy = controller.live_policy
        return {'kind':'hk-photography-demo-v1', 'pid':os.getpid(), 'project_id':project_id,
                'live':policy.enabled, 'api_budget':policy.api_budget,
                'action_cap':policy.live_action_cap, 'iterations':policy.max_iterations,
                **controller.lifecycle_status()}
    def drain(request: Request):
        if not hmac.compare_digest(request.headers.get('X-HK-Control',''), token):
            raise HTTPException(status_code=403, detail='Control token required')
        controller.begin_shutdown()
        return status()
    server.add_api_route('/hk-demo/status', status, methods=['GET'])
    server.add_api_route('/hk-demo/drain', drain, methods=['POST'])


if __name__ == '__main__':
    main()
