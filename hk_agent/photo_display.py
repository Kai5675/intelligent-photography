"""Presentation of camera receipts; never produces commands for the Agent."""
import math

# Directions describe the camera. Orbit directions are viewed from above.
MOTIONS = {
    'orbit': ('↻', '逆时针环绕', '顺时针环绕', '°', '从上方看，围绕主体改变观察面。'),
    'pan': ('↔', '向左摇镜', '向右摇镜', '°', '机位不动，水平转动镜头。'),
    'tilt': ('↕', '向上仰拍', '向下俯拍', '°', '机位不动，改变镜头俯仰。'),
    'dolly': ('⇄', '向前推近', '向后拉远', ' 场景单位', '沿镜头视线移动，改变主体在画面中的大小。'),
    'truck': ('↔', '向右横移', '向左横移', ' 场景单位', '沿相机横轴移动机位。'),
    'pedestal': ('↕', '升高机位', '降低机位', ' 场景单位', '沿世界竖轴移动机位。'),
    'elevate': ('↕', '升高机位', '降低机位', ' 场景单位', '改变相机相对主体的高度。'),
}


def describe(action):
    name = action.get('name') or action.get('operation')
    value = action.get('value', action.get('amount'))
    if name not in MOTIONS or type(value) not in (int, float) or not math.isfinite(value):
        return '未识别的动作（见原始记录）'
    icon, positive, negative, unit, help_text = MOTIONS[name]
    if name == 'orbit' and value > 0:
        icon = '↺'
    return f'{icon} {positive if value >= 0 else negative} {abs(value):g}{unit} · {help_text}'


def actions_list(raw):
    return raw if isinstance(raw, list) else [raw] if raw else []


def executed(state):
    by_capture = {}
    for row in state.get('actions', []):
        after = row.get('after') or {}
        if after.get('valid') and after.get('capture_id') and (row.get('validation') or {}).get('ok'):
            by_capture.setdefault(after['capture_id'], []).extend(actions_list(row.get('action')))
    return by_capture


def outcome(reason, has_motion):
    if reason in ('SEMANTIC_TASK_SATISFIED', 'BASIC_COMPOSITION_SATISFIED'):
        return '成功 · ' + ('摄影任务通过验收' if reason.startswith('SEMANTIC') else '二维构图通过验收')
    if reason == 'USER_STOPPED':
        return '用户停止 · 已结束摄影'
    limited = {'BUDGET_EXHAUSTED':'已用完预算', 'NO_PROGRESS':'连续调整未见改善',
               'OSCILLATION':'反复调整', 'INEFFECTIVE_MOTION':'未测到有效移动',
               'SEMANTIC_UNCERTAIN':'观察面不确定', 'DIRECTION_UNCERTAIN':'环绕方向不确定',
               'VIEW_CHANGE_FORBIDDEN':'当前任务要求保持观察面'}
    return (('部分完成' if has_motion else '失败（尚无有效动作）')+' · '+limited[reason] if reason in limited
            else '失败 · 摄影中断，请查看技术详情')
