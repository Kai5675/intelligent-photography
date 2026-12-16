"""Audited transport and independent whole-task budgets; no network on import."""
import base64
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .adapters import CommercialModel


class ExperimentFault(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def safe_json(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {k: safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_json(v) for v in value]
    return value


class Audit:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.context = {}
        self.listener = None
        self.camera = None
        self.secrets = [os.environ.get(n, '') for n in ('DASHSCOPE_API_KEY',)]

    def clean(self, value):
        text = json.dumps(safe_json(value), ensure_ascii=False, allow_nan=False)
        for key in self.secrets:
            if key:
                text = text.replace(key, '[REDACTED]')
        return text

    def event(self, event, **fields):
        with (self.directory / 'decision_trace.jsonl').open('a', encoding='utf-8') as f:
            f.write(self.clean({'event': event, **fields}) + '\n')

        if self.listener:
            self.listener(event, fields)

    def model(self, event, **fields):
        with (self.directory / 'model_requests.jsonl').open('a', encoding='utf-8') as f:
            f.write(self.clean({'event': event, **fields}) + '\n')

    def save(self, name, value):
        (self.directory / name).write_text(self.clean(value) + '\n', encoding='utf-8')


class Budget:
    def __init__(self, *, logical, sends, actions, renders, candidates=None):
        self.limits = {'logical_requests': logical, 'send_attempts': sends, 'actions': actions,
                       'renders': renders, 'candidate_attempts': actions if candidates is None else candidates}
        self.used = dict.fromkeys(self.limits, 0)
        self.used.update(actual_network_sends=0, simulated_sends=0)

    def check(self, key):
        if self.used[key] >= self.limits[key]:
            raise ExperimentFault('BUDGET_EXHAUSTED', key + ' task budget exhausted')

    def reserve(self, key):
        self.check(key)
        self.used[key] += 1

    def ensure_api_available(self):
        self.check('logical_requests')
        self.check('send_attempts')

    def reserve_api(self):
        self.ensure_api_available()
        self.reserve('logical_requests')

    def send(self, live):
        self.reserve('send_attempts')
        self.used['actual_network_sends' if live else 'simulated_sends'] += 1

    def snapshot(self):
        return {'limits': self.limits, 'used': self.used.copy()}


@contextmanager
def offline_network_guard():
    old_connect, old_create = socket.socket.connect, socket.create_connection
    def deny(*args, **kwargs):
        raise AssertionError('Offline acceptance must never open a network connection.')
    socket.socket.connect = deny
    socket.create_connection = deny
    try:
        yield
    finally:
        socket.socket.connect, socket.create_connection = old_connect, old_create


class BufferedResponse(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(data)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPGate:
    def __init__(self, audit, budget, *, live=False, delegate=None, fixture=None, max_tokens=None):
        self.audit, self.budget, self.live = audit, budget, live
        self.delegate, self.fixture = delegate, fixture
        self.max_tokens = max_tokens

    def open(self, request, timeout=None):
        endpoint = urlsplit(request.full_url)
        if endpoint.scheme != 'https' or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ExperimentFault('INVALID_API_ENDPOINT', 'HTTPS endpoint without embedded credentials required.')
        payload = json.loads(request.data)
        if self.max_tokens is not None:
            payload['max_tokens'] = self.max_tokens
            request.data = json.dumps(payload).encode('utf-8')
        context = self.audit.context.copy()
        expected_images = context.get('images', [])
        content = payload['messages'][0]['content']
        prompts = [x['text'] for x in content if x['type'] == 'text']
        images = [x['image_url']['url'] for x in content if x['type'] == 'image_url']
        if len(images) != len(expected_images):
            raise AssertionError('Image audit context differs from actual request.')
        image_rows = []
        for uri, name in zip(images, expected_images):
            data = base64.b64decode(uri.split(',', 1)[1])
            digest = hashlib.sha256(data).hexdigest()
            if digest != hashlib.sha256(Path(name).read_bytes()).hexdigest():
                raise AssertionError('Actual model image bytes differ from the frozen input.')
            image_rows.append({'path': name, 'sha256': digest, 'bytes': len(data)})
        self.budget.send(self.live)  # Counts failed and retried sends before dispatch.
        if getattr(self.audit, 'listener', None):
            self.audit.listener('web_send', {'request_number':self.budget.used['send_attempts']})
        self.audit.model('request', **context, transport='LIVE' if self.live else 'OFFLINE_FIXTURE',
            actual_prompt='\n'.join(prompts), actual_images=image_rows,
            model_configuration={k: v for k, v in payload.items() if k != 'messages'},
            endpoint_origin=endpoint.hostname, timeout=timeout,
            serialized_body_sha256=hashlib.sha256(request.data).hexdigest(), budgets=self.budget.snapshot())
        started = time.monotonic()
        try:
            if self.live:
                with self.delegate(request, timeout=timeout) as response:
                    data, status = response.read(2 * 1024 * 1024), getattr(response, 'status', 200)
            else:
                data = json.dumps(self.fixture(payload, context), ensure_ascii=False).encode('utf-8')
                status = 200
            # Preserve even malformed provider output before the native parser rejects it.
            self.audit.model('raw_transport_response', request_id=context.get('request_id'),
                phase=context.get('phase'), attempt=context.get('attempt', 1),
                body=data.decode('utf-8', errors='replace'), http_status=status,
                elapsed_seconds=time.monotonic() - started)
            parsed = json.loads(data)
            self.audit.model('response', request_id=context.get('request_id'), phase=context.get('phase'),
                attempt=context.get('attempt', 1), raw_response=parsed, usage=parsed.get('usage'),
                elapsed_seconds=time.monotonic() - started, http_status=status,
                transport='LIVE' if self.live else 'OFFLINE_FIXTURE')
            return BufferedResponse(data, status)
        except urllib.error.HTTPError as error:
            body = error.read(65536)
            self.audit.model('error', request_id=context.get('request_id'), kind='HTTPError', status=error.code,
                             phase=context.get('phase'), attempt=context.get('attempt', 1),
                             response_body=body.decode('utf-8', errors='replace'),
                             elapsed_seconds=time.monotonic() - started)
            message = body.decode('utf-8', errors='replace').lower()
            if error.code in {401, 403, 404} or (error.code == 400 and any(
                    word in message for word in ('modelnotfound', 'model_not_found', 'model not found', 'invalid model', 'model does not exist'))):
                raise ExperimentFault('SHARED_API_UNAVAILABLE', 'Authentication/model availability failure; stop without retry.') from None
            raise urllib.error.HTTPError(error.url, error.code, error.msg, error.hdrs, io.BytesIO(body)) from None
        except Exception as error:
            self.audit.model('error', request_id=context.get('request_id'), kind=type(error).__name__,
                             elapsed_seconds=time.monotonic() - started)
            raise


class RecordedCommercialModel(CommercialModel):
    def __init__(self, experiment_audit, gate, **kwargs):
        super().__init__(**kwargs)
        self.experiment_audit = experiment_audit
        self._open_request = gate.open

    def compare(self, current, target, subject):
        self.experiment_audit.context = {'request_id': f'basic-{self.used + 1}', 'phase': 'analysis',
            'attempt': 1, 'images': [str(current), str(target)]}
        result = super().compare(current, target, subject)
        self.experiment_audit.model('parsed', request_id=self.experiment_audit.context['request_id'], result=result)
        return result


@contextmanager
def model_environment(live, model):
    keys = ('DASHSCOPE_API_KEY', 'MCP_MODEL', 'MCP_API_BASE')
    before = {k: os.environ.get(k) for k in keys}
    if not live:
        os.environ['DASHSCOPE_API_KEY'] = 'offline-test-not-a-real-key'
        os.environ['MCP_API_BASE'] = 'https://offline.invalid/v1'
    os.environ['MCP_MODEL'] = model
    try:
        yield
    finally:
        for k, value in before.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = value
