"""Explicit Demo grants, task budgets and a local camera lease. No network on import."""

from dataclasses import dataclass
from pathlib import Path
import os
from urllib.parse import urlsplit

from .adapters import ROOT
from .core import AgentFault


@dataclass(frozen=True)
class LivePolicy:
    allow_api: bool = False
    allow_remote: bool = False
    allow_live_vlm: bool = False
    api_budget: int = 0
    live_action_cap: int = 0
    max_iterations: int = 0
    config: Path = ROOT/'configs/rehearsal.json'

    @property
    def enabled(self):
        return self.allow_api and self.allow_remote and self.allow_live_vlm

    def validate(self):
        if not self.enabled:
            raise AgentFault('LIVE_NOT_AUTHORIZED', 'Live需要启动时同时明确授权API、远程执行与Live VLM。')
        for value, low, high in ((self.api_budget,1,5),(self.live_action_cap,0,4),
                                  (self.max_iterations,0,self.live_action_cap)):
            if type(value) is not int or not low <= value <= high:
                raise AgentFault('INVALID_CONFIG', 'Live预算须为整数：API 1～5、动作0～4，迭代数不得超过动作授权。')


class TaskBudget:
    def __init__(self, job, api, actions):
        self.job = job
        self.limits = {'api':api, 'actions':actions, 'renders':actions+1}
        self.used = dict.fromkeys(self.limits, 0)

    def check_stop(self):
        if self.job.cancel.is_set():
            raise AgentFault('USER_STOPPED', '停止请求已生效，不再提交新的摄影操作。')

    def ensure_api_available(self):
        self.check_stop()
        if self.used['api'] >= self.limits['api']:
            raise AgentFault('API_BUDGET_EXHAUSTED', 'API额度已耗尽，不再发出请求。')

    def reserve_api(self):
        self.ensure_api_available()
        self.used['api'] += 1

    def ensure_action_available(self):
        self.ensure_api_available()  # Reserve capacity for feedback after the next action.
        if self.used['actions'] >= self.limits['actions']:
            raise AgentFault('ACTION_BUDGET_EXHAUSTED', '摄影动作额度已耗尽。')
        if self.used['renders'] >= self.limits['renders']:
            raise AgentFault('RENDER_BUDGET_EXHAUSTED', '没有下一动作所需的取图额度。')

    def reserve_action(self):
        self.ensure_action_available()
        self.used['actions'] += 1

    def before_camera_write(self):
        self.check_stop()

    def reserve_render(self):
        # A dispatched camera operation must finish capture/readback even if stopped.
        if self.used['renders'] >= self.limits['renders']:
            raise AgentFault('RENDER_BUDGET_EXHAUSTED', '渲染额度已耗尽。')
        self.used['renders'] += 1

    def snapshot(self):
        return {'used':dict(self.used), 'limits':dict(self.limits)}


class CameraLease:
    """OS-held local process lock; not a lock on other machines or independent CLIs."""
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open('a+b')
        try:
            if path.stat().st_size == 0:
                self.file.write(b'0'); self.file.flush()
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise AgentFault('DEMO_BUSY', '另一个本机Demo进程占用了远程相机。') from None

    def close(self):
        if not self.file.closed:
            self.file.close()  # OS releases the byte-range lock, including on process exit.


def check_model_configuration():
    """Validate configuration, not service availability; never send a paid probe."""
    if not os.environ.get('DASHSCOPE_API_KEY', '').strip():
        raise AgentFault('MISSING_API_KEY', 'DASHSCOPE_API_KEY未设置，未发送模型请求。')
    base = urlsplit(os.environ.get('MCP_API_BASE', 'https://dashscope.aliyuncs.com/compatible-mode/v1'))
    if base.scheme != 'https' or not base.hostname or base.username or base.password or base.query or base.fragment:
        raise AgentFault('INVALID_CONFIG', '模型地址须为不含凭据、查询参数的HTTPS API地址。')
    if not os.environ.get('MCP_MODEL', 'qwen4-max').strip():
        raise AgentFault('INVALID_CONFIG', '模型名称不能为空。')
