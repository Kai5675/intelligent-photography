"""Independent local CLI: python -B -m hk_agent --mode mock."""

import argparse
import json
from pathlib import Path
import uuid

from .adapters import (ROOT, CommercialModel, FixtureModel, ImageStore, LMHTools,
                       MockExecutor, PairAnalyzer, load_scene)
from .core import Agent, AgentFault, Config


def main(argv=None, *, execution_budget=None, request_guard=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['mock','hybrid','rehearsal','live'], default='mock')
    parser.add_argument('--model', choices=['fixture','opencv','api'])
    parser.add_argument('--executor', choices=['mock','live'])
    parser.add_argument('--transfer', choices=['scp','sftp'], help='Explicit live image transport; default stays scp')
    parser.add_argument('--config', type=Path)
    parser.add_argument('--scenario', choices=['normal','same','stalled'], default='normal')
    parser.add_argument('--route', choices=['basic','scripted'], default='basic')
    parser.add_argument('--max-iterations', type=int)
    parser.add_argument('--allow-multiround', action='store_true', help='Authorize bounded rehearsal actions; default ceiling three')
    parser.add_argument('--allow-live-vlm', action='store_true', help='Explicitly authorize paid VLM plus real basic photography')
    parser.add_argument('--live-action-cap', type=int, choices=range(0,5), default=0,
                        help='Explicit live VLM action cap, 0..4; default prohibits motions')
    parser.add_argument('--rehearsal-action-cap', type=int, choices=range(1,13), default=3,
                        help='Explicit rehearsal ceiling, max twelve; aggregate experiments use the fixed budgeted driver')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--allow-api', action='store_true')
    parser.add_argument('--api-budget', type=int, default=0)
    parser.add_argument('--allow-remote', action='store_true', help='Explicitly allow writes to the dedicated HK instance')
    parser.add_argument('--action', nargs=3, metavar=('NAME','VALUE','UNIT'), help='One specified action through the shared Agent API')
    parser.add_argument('--restore-baseline', action='store_true')
    args = parser.parse_args(argv)
    defaults={'mock':('fixture','mock'),'hybrid':('api','mock'),'rehearsal':('opencv','live'),'live':('api','live')}
    selected_model=args.model or defaults[args.mode][0]
    selected_executor=args.executor or defaults[args.mode][1]
    remote=selected_executor=='live'
    if args.transfer and not remote:
        parser.error('--transfer applies only to the live executor')
    if remote and (not args.allow_remote or args.route!='basic'):
        parser.error('Real execution requires --allow-remote and basic mode')
    paid_live=remote and selected_model=='api'
    if paid_live and (args.mode!='live' or not args.allow_live_vlm):
        parser.error('Real VLM plus real execution requires --mode live --allow-live-vlm')
    if paid_live and args.action:
        parser.error('Live VLM actions must pass through the decision loop')
    if remote and selected_model=='fixture':
        parser.error('Historical fixture mask is not calibrated for live use; use --model opencv')
    if selected_model=='api' and (not args.allow_api or not 1<=args.api_budget<=5):
        parser.error('API requires explicit approval, --allow-api and --api-budget 1..5')
    config_path=args.config or ROOT/('configs/rehearsal.json' if remote else 'configs/offline.json')
    config=json.loads(config_path.read_text(encoding='utf-8'))
    resolve=lambda p:(ROOT/Path(p)).resolve()
    mapping={k:resolve(v) for k,v in config['case_scenes'].items()}
    scene=load_scene(config['case_id'],mapping,manifest=resolve(config.get('manifest','lmh/data/manifest.csv')))
    limits=dict(config['limits']);limits.update(route=args.route,requirements=config['requirements'])
    if args.max_iterations is not None:limits['max_iterations']=args.max_iterations
    settings=Config(**limits)
    if paid_live and settings.max_iterations>args.live_action_cap:
        parser.error('Live iterations exceed the explicit live-action-cap')
    if remote and settings.max_iterations>1 and not (args.allow_multiround and (
            (args.mode=='rehearsal' and settings.max_iterations<=args.rehearsal_action_cap)
            or (paid_live and settings.max_iterations<=args.live_action_cap))):
        parser.error('Multiple real actions require rehearsal --allow-multiround and an explicit bounded action cap')
    if remote and args.scenario!='normal':parser.error('Replay scenarios are only valid with a mock executor')
    current=resolve(config['current_image']) if not remote else None
    target=current if args.scenario=='same' else resolve(config['target_image'])
    output=(args.output or ROOT/'test-results'/('agent-'+uuid.uuid4().hex[:12])).resolve()
    if output.exists() and any(output.iterdir()):parser.error('Output directory is not empty; preserve previous results')
    tools=LMHTools()
    specified_action=None
    if args.action:
        from .core import number
        try:
            specified_action={'name':args.action[0],'value':number(float(args.action[1]),'action.value'),'unit':args.action[2]}
        except ValueError:
            parser.error('Action value must be a finite number')
        if tools.motion_units.get(specified_action['name']) != specified_action['unit']:
            parser.error('Action requires a supported name and matching explicit unit')
        if settings.max_iterations<1:
            parser.error('Specified action requires max-iterations >=1')
    if remote:
        from .live import configured_live_executor
        live=config['live']
        transfer_method = args.transfer or live.get('transfer','scp')
        if transfer_method not in ('scp','sftp'):
            parser.error('live.transfer must be scp or sftp')
        executor=configured_live_executor(tools,config,output,transfer=transfer_method,budget=execution_budget)
        if executor.scene!=scene:raise AgentFault('SCENE_MAPPING_MISMATCH','Agent and executor scene configurations differ')
    else:
        frames=[current if args.scenario=='stalled' else target]*(settings.max_iterations+1)
        executor=MockExecutor(tools,scene['start_pose'],current,[{'frame':f} for f in frames])
    if selected_model=='api':
        model=CommercialModel(budget=args.api_budget,permit_api=args.allow_api,request_guard=request_guard)
    elif selected_model=='opencv':
        from .live import OpenCVRedFixtureMeasurement
        model=FixtureModel(OpenCVRedFixtureMeasurement())
    else:
        model=FixtureModel()
    agent=Agent(tools=tools,analyzer=PairAnalyzer(model),executor=executor,images=ImageStore(output/'frames'),
        scene=scene,case_id=config['case_id'],subject=config['subject'],target=target,output=output,config=settings)
    agent.state.update(mode=args.mode,model_adapter=selected_model,execution_adapter=selected_executor,api_requests_used=0,
        simulation_notice=('REAL_VLM_REAL_CAMERA_AND_NEW_RENDER' if paid_live else
                           'REAL_CAMERA_AND_NEW_RENDER; fixture measurement only, no VLM') if remote else 'SIMULATED_CAMERA_WITH_HISTORICAL_REPLAY')
    if remote:executor.audit=agent.log
    if selected_model=='api':model.audit=agent.log
    agent.log('task_initialized',mode=args.mode,model=selected_model,executor=selected_executor,subject=config['subject'],
        scene_file=str(mapping[config['case_id']]),target_image=str(target),api_budget=args.api_budget if selected_model=='api' else 0)
    interrupted=False
    try:
        if args.action:
            if agent.initialize():
                agent.analyze_current()
                if agent.execute_action(specified_action):
                    agent.analyze_current()
                    agent.stop('EXPLICIT_ACTION_COMPLETED')
        else:
            agent.run()
    except KeyboardInterrupt:
        interrupted=True
        agent.uncertain_execution('USER_INTERRUPTED', 'User interrupted; no automatic retry or restore')
    except Exception as e:
        agent.stop(getattr(e,'reason','TASK_FAILED'),e)
    finally:
        try:
            if remote and args.restore_baseline and not interrupted:
                from copy import deepcopy
                agent.state['last_execution_observation']=deepcopy(agent.state['current'])
                if agent.state['current'] and agent.state['current'].get('pose') is not None:
                    try:
                        restored=executor.restore_baseline()
                        agent.state['restoration']={'ok':True,'pose':restored,'new_image':False}
                        agent.state['current']={'pose':restored,'image':None,'score':None,'composition':None,'valid':False}
                    except Exception as e:
                        agent.state['restoration']={'ok':False,'error':str(e)}
                        agent.uncertain_execution('RESTORE_FAILED',e)
                else:
                    agent.state['restoration']={'ok':False,'skipped':'Unknown pose; no blind restore'}
        finally:
            try:
                if remote:
                    executor.close()
            finally:
                if selected_model=='api':agent.state['api_requests_used']=model.used
                agent.persist()
    result=agent.state
    print(json.dumps({'stop_reason':result['stop_reason'],'iterations':result['iterations'],
        'best_score':result['best']['score'] if result['best'] else None,'result':str(output/'result.json'),
        'photographic_success_verified':False},ensure_ascii=False))
    return 0 if result['stop_reason'] in {'BASIC_COMPOSITION_SATISFIED','MAX_ITERATIONS','NO_IMPROVEMENT','EXPLICIT_ACTION_COMPLETED','API_BUDGET_EXHAUSTED'} else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (AgentFault, OSError, ValueError, KeyError) as e:
        raise SystemExit(type(e).__name__+': '+str(e)) from None
