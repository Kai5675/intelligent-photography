"""Single-frame feedback policy. No plans, executable model text or target pose."""
from copy import deepcopy
from dataclasses import asdict, dataclass
import json

from .adapters import CommercialModel
from .core import Agent, AgentFault, BOUNDARY_EPSILON, number, same_pose


@dataclass(frozen=True)
class Task:
    instruction: str
    mode: str = 'match_view'   # keep_view requires a same-face reference
    unsupported_required: tuple = ()

    def __post_init__(self):
        if self.mode not in ('match_view', 'keep_view', 'composition_only') or not self.instruction.strip():
            raise AgentFault('INVALID_CONFIG', 'Specify instruction and view constraint')


class SemanticModel(CommercialModel):
    request_limit = 6
    context = None

    def compare(self, current, target, subject):
        prompt = f"""你是摄影测量助手。图1为本轮真实当前图，图2为固定参考目标。主体名称必须原样填写 {subject}。
任务与上次观测数据 {json.dumps(self.context, ensure_ascii=False)}
只比较同一主体。以整件主体可见轮廓的紧包围框为准，排除投影和背景。左上原点，向右下为正，中心和高度归一化至0..1。看不清、找不到或严重裁切只返回 {{"error":"subject_lost"}}。
描述两图各自可见的部件、侧面、轮廓及相对宽度。单独判断水平观察面是否基本相符，检查局部特征的左右次序、遮挡、端面与侧面比例，不能只看粗略标签。忽略单纯平移、大小、光照和俯仰差异。明确区分视角变化与画面偏移。
仅match_view且确有明显水平视角差异才建议一次环绕。相机绕主体移动，重新看向锚点。由世界+Z向下看，ccw为逆时针(+X转向+Y)，cw为顺时针(+Y转向+X)。沿当前画面右侧移动相机是ccw，向左是cw。结合可见面的朝向，选向目标暴露面的较短路线，估计实际所需角度。无法可靠判断方向就选uncertain，不要猜测。上次建议不构成计划，重新看图核实进展。只调构图或保持观察面禁止环绕。无须执行的高度差不算未支持要求，任务明确要求且工具无法完成的升降、变焦、精确空间复原等列入unsupported_requirements。
只返回一个JSON对象，中文简述依据。current和target各含subject,center:[x,y],height_ratio,view_angle,camera_height,features(非空字符串),fully_visible(布尔)。其余顶层字段如下
view_match 取 matched/mismatched/uncertain
features_match 布尔，关键可见面及比例是否相符
evidence 非空字符串，逐图对照证据
confidence 取 high/medium/low
orbit 对象，仅含 direction 取 cw/ccw/none/uncertain 和 degrees 非负数(0至180度，none或uncertain为0)
progress 取 initial/improved/unchanged/worse/uncertain
effect 字符串，说明上次动作是否产生预期效果，首轮填初始
unsupported_requirements 字符串数组。不要输出代码、矩阵或多步指令。"""
        response = self._send_pair(current, target, prompt)
        if 'error' in response:
            raise AgentFault('SUBJECT_UNSAFE' if response['error'] == 'subject_lost'
                             else 'INVALID_SEMANTIC_OUTPUT', 'No reliable observation')
        return response


def check_observation(data, first):
    def require(ok, field):
        if not ok:
            raise AgentFault('INVALID_SEMANTIC_OUTPUT', field)

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    for key in ('current', 'target'):
        frame = data[key]
        require(all(text(frame.get(k)) for k in ('features', 'view_angle', 'camera_height')), key)
        if frame.get('fully_visible') is not True or frame['height_ratio'] <= 0:
            raise AgentFault('SUBJECT_UNSAFE', key)
    require(isinstance(data.get('unsupported_requirements'), list), 'unsupported_requirements')
    require(data.get('view_match') in ('matched', 'mismatched', 'uncertain'), 'view_match')
    require(type(data.get('features_match')) is bool, 'features_match')
    require(text(data.get('evidence')) and text(data.get('effect')), 'evidence/effect')
    require(data.get('confidence') in ('high', 'medium', 'low'), 'confidence')
    require(data.get('progress') in (('initial',) if first else
            ('improved', 'unchanged', 'worse', 'uncertain')), 'progress')
    proposal = data.get('orbit')
    require(isinstance(proposal, dict) and set(proposal) == {'direction', 'degrees'}, 'orbit')
    direction = proposal['direction']
    require(direction in ('ccw', 'cw', 'none', 'uncertain'), 'direction')
    magnitude = number(proposal['degrees'], 'degrees', 0, 180)
    require(magnitude >= .1 if direction in ('ccw', 'cw') else magnitude == 0, 'magnitude')
    return magnitude * {'ccw': 1, 'cw': -1, 'none': 0, 'uncertain': 0}[direction]


class SemanticAgent(Agent):
    def __init__(self, *, task, **kwargs):
        super().__init__(**kwargs)
        self.task = task
        self.state.update(task=asdict(task), strategy='semantic-lite', decisions=[])

    def decide(self, measured, target, data):
        history = self.state['decisions']
        signed = check_observation(data, not history)
        err = self.state['current']['composition_error']
        limits = self.config.composition_limits(target.height_ratio)
        errors = {'center': max(err['horizontal'], err['vertical']), 'height_ratio': err['height_ratio']}
        framed = all(errors[k] <= limits[k] + BOUNDARY_EPSILON for k in self.config.requirements)
        view = data['view_match']
        matched = (view == 'matched' and data['features_match'] and data['confidence'] != 'low'
                   and data['orbit']['direction'] == 'none')
        required = self.task.mode != 'composition_only'
        row = dict(observation=data, pose=self.state['current']['pose'], errors=err,
                   framed=framed, view_ok=matched, view_required=required, proposed_degrees=signed,
                   capture_id=self.state['current']['capture_id'], action=None)
        previous = history[-1] if history else None
        history.append(row)
        if required and not matched:
            if (view != 'mismatched' or data['features_match'] or data['confidence'] == 'low'):
                return 'SEMANTIC_UNCERTAIN'
            if self.task.mode != 'match_view':
                return 'VIEW_CHANGE_FORBIDDEN'
            if not signed:
                return 'DIRECTION_UNCERTAIN'
            if not self.scene.get('orbit'):
                return 'ORBIT_UNAVAILABLE'
            limit = number(self.scene['orbit']['max_degrees'], 'scene orbit limit', .1, 120)
            row['limit'] = limit
            action = dict(name='orbit', unit='degree', value=max(-limit, min(limit, signed)))
        elif framed:
            return 'SEMANTIC_TASK_SATISFIED'
        else:
            goal = target.goal()
            if 'center' not in self.config.requirements:
                goal['target_center'] = list(measured.center)
            if 'height_ratio' not in self.config.requirements:
                goal['target_height_ratio'] = measured.height_ratio
            translated = self.tools.goal_to_actions(goal, list(measured.center), measured.height_ratio,
                max_actions=1, explain=True, **self.config.translator_options())
            self.log('translation', result=translated, controls=self.config.translator_options())
            if translated.get('status') != 'ok' or len(translated.get('actions', [])) != 1:
                return 'TRANSLATOR_NO_ACTION'
            action = translated['actions'][0]
            if action.get('name') not in ('pan', 'tilt', 'dolly'):
                return 'INVALID_ACTION'
        if self.state['iterations'] >= min(6, self.config.max_iterations):
            return 'BUDGET_EXHAUSTED'
        if previous:
            last = previous['action']
            stalled = data['progress'] in ('unchanged', 'worse', 'uncertain')
            if last['name'] != 'orbit':
                axis = {'pan': 'horizontal', 'tilt': 'vertical', 'dolly': 'height_ratio'}[last['name']]
                stalled = err[axis] >= previous['errors'][axis] - self.config.improvement_epsilon
            row['stalls'] = previous.get('stalls', 0)+1 if stalled else 0
            if row['stalls'] >= 2:
                return 'NO_PROGRESS'
            moves = [r['action']['value'] for r in history[:-1] if r['action']['name'] == action['name']]
            if len(moves) >= 2 and moves[-2]*moves[-1] < 0 and moves[-1]*action['value'] < 0:
                return 'OSCILLATION'
        row['action'] = action
        return None

    def confirm_pose(self, current, reason):
        try:
            if same_pose(self.executor.read_pose(), current['pose']):
                return True
        except Exception as error:
            self.uncertain_execution('POSE_UNKNOWN', error)
            return False
        self.uncertain_execution(reason, 'Stale frame')
        return False

    def run(self):
        if self.config.route != 'semantic-lite':
            return self.stop('UNKNOWN_ROUTE')
        if self.task.unsupported_required or not self.config.requirements or set(self.config.requirements)-{'center','height_ratio'}:
            return self.stop('UNSUPPORTED_REQUIREMENT')
        if not self.initialize():
            return self.state
        try:
            while True:
                current = self.state['current']
                if not self.confirm_pose(current, 'POSE_CHANGED_BEFORE_ANALYSIS'):
                    return self.state
                last = self.state['decisions'][-1] if self.state['decisions'] else None
                self.analyzer.model.context = dict(task=asdict(self.task), pose=current['pose'],
                    anchor=self.scene.get('anchor'), axes=self.scene.get('subject_orientation'),
                    previous=None if not last else dict(action=last['action'], observed=last['observation']['current']))
                measured, target = self.analyze_current()
                # The scene can change while waiting for a visual response, even on a zero-action stop.
                if not self.confirm_pose(current, 'POSE_CHANGED_DURING_ANALYSIS'):
                    return self.state
                reason = self.decide(measured, target, deepcopy(self.analyzer.last_output))
                row = self.state['decisions'][-1]
                self.log('decision', decision=row, reason=reason)
                if reason:
                    return self.stop(reason)
                if not self.execute_action(row['action']):
                    return self.state
                if same_pose(self.state['current']['pose'], row['pose']):
                    return self.stop('INEFFECTIVE_MOTION')
        except Exception as error:
            if not self.state['current']['valid']:
                return self.uncertain_execution('POSE_UNKNOWN', error)
            return self.stop(getattr(error, 'reason', 'ANALYSIS_FAILED'), error)
