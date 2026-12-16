# -*- coding: utf-8 -*-
"""
LMH 工具脚本（六合一）：predict / validate / score / reset / step / preview
把 tools.json 里约定的 6 个函数全部实现在一个文件里，不用管之前拆开的那些。

用法示例：
    python lmh_tools.py predict 当前图 目标图 "靠近主体"
    python lmh_tools.py validate                       # 跑内置自测
    python lmh_tools.py score 图1 图2
    python lmh_tools.py reset case_id
    python lmh_tools.py step '{"name":"pan","value":5,"unit":"degree"}' [case_id]
    python lmh_tools.py preview '{"name":"pan","value":5,"unit":"degree"}' [case_id]

依赖：
    predict 需要密钥（predict_config.json 或环境变量）—— 由 A 提供
    score 需要 Pillow： pip install pillow
    reset/step/preview 需要 MCP 桥在线（本地桥 :9877 + SSH 隧道）
"""
import os
import re
import sys
import json
import math
import time
import base64
import mimetypes
import csv
import subprocess
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))


class ToolError(Exception):
    """所有工具共用的可读错误类型。"""
    pass


# ------------------------------------------------------------
# 严格数值校验（A 2026-12-02 决定：只接受有限实数，拒绝 bool / 字符串）
# ------------------------------------------------------------
FLOAT_EPS = 1e-9   # 0.05 死区判定的容差，避免 0.55-0.50 这类尾数误差误触发


def _strict_number(value, field):
    """返回 float。bool、字符串、非数字、NaN、inf 一律抛 ToolError。"""
    if isinstance(value, bool) or isinstance(value, str):
        raise ToolError("%s 必须是数字（不接受布尔或字符串），实际 %r" % (field, value))
    if not isinstance(value, (int, float)):
        raise ToolError("%s 必须是数字，实际 %r" % (field, value))
    v = float(value)
    if not math.isfinite(v):
        raise ToolError("%s 必须是有限数值（不接受 NaN / inf）" % field)
    return v


def _strict_ratio(value, field):
    """0~1 的严格实数。"""
    v = _strict_number(value, field)
    if not (0.0 <= v <= 1.0):
        raise ToolError("%s 需在 0~1，实际 %r" % (field, v))
    return v


def _strict_center(value, field):
    """恰好两个元素、各在 0~1 的数组，返回 [x, y]。"""
    if not isinstance(value, (list, tuple)):
        raise ToolError("%s 必须是 [x, y] 数组，实际 %r" % (field, value))
    if len(value) != 2:
        raise ToolError("%s 必须恰好 2 个元素，实际 %d 个" % (field, len(value)))
    return [_strict_ratio(value[0], field + "[0]"),
            _strict_ratio(value[1], field + "[1]")]


# ------------------------------------------------------------
# 标识符校验（case_id 与 run_id 严格区分，同时防路径穿越）
# ------------------------------------------------------------
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _check_id(value, field):
    """case_id / run_id 只允许字母数字与 ._-，且必须以字母或数字开头。"""
    s = str(value)
    if not _ID_RE.match(s):
        raise ToolError("%s 只允许字母、数字与 ._-（且以字母或数字开头），实际 %r" % (field, value))
    return s


# ============================================================
# 公共：调用 MCP 工具（reset/step/preview 用）
# ============================================================
MCP_URL = "http://127.0.0.1:9877/mcp"
MCP_TIMEOUT = 180


def call_tool(name, arguments=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": arguments or {}}}
    req = urllib.request.Request(
        MCP_URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=MCP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise ToolError("MCP 返回 HTTP %s: %s" % (e.code, e.read().decode("utf-8", "ignore")[:300]))
    except urllib.error.URLError as e:
        raise ToolError("连不上 MCP 桥 %s（检查桥/SSH隧道）: %s" % (MCP_URL, e.reason))
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise ToolError("MCP 返回不是合法 JSON: %s" % body[:200])
    if "error" in data:
        raise ToolError("MCP 报错: %s" % json.dumps(data["error"], ensure_ascii=False)[:300])
    try:
        text = data["result"]["content"][0]["text"]
        res = json.loads(text) if isinstance(text, str) else text
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
        raise ToolError("解析 MCP 返回失败: %s。原文前 300 字: %s" % (e, body[:300]))
    if isinstance(res, dict) and res.get("ok") is False:
        raise ToolError("工具 %s 失败: %s" % (name, res.get("msg", res)))
    return res


def get_camera_pose():
    res = call_tool("get_camera_pose")
    loc = res.get("location") or res.get("pose")
    rot = res.get("rotation")
    if not loc or rot is None:
        raise ToolError("get_camera_pose 返回缺 location/rotation: %s" % res)
    return {"location": list(loc), "rotation": list(rot)}


def _set_pose(pose):
    call_tool("set_camera_pose", {
        "x": pose["location"][0], "y": pose["location"][1], "z": pose["location"][2],
        "rx": pose["rotation"][0], "ry": pose["rotation"][1], "rz": pose["rotation"][2]})


# ============================================================
# ① predict：双图推理（需要 A 的密钥）
# ============================================================
PREDICT_DEFAULT = {
    "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key_env": "DASHSCOPE_API_KEY",
    "model": "qwen3-vl-plus",
    "timeout": 60,
}
PREDICT_PROMPT = """你是虚拟摄影控制专家。第一张图是当前画面，第二张图是目标画面。
比较主体位置、大小、观察角度、透视关系和构图差异。
只输出一个 JSON 对象描述"希望画面变成什么样"，不要输出相机三维坐标或移动指令。
字段：subject（主体名）、target_center（[x,y] 归一化位置 0~1）、
target_height_ratio（主体高度占比 0~1）、view_angle（如 front_right）、
camera_height（如 slightly_above_subject）、focal_length_mm（焦距，首周可省略）。
只输出 JSON，不要解释文字或代码块。"""


def _predict_config():
    cfg = dict(PREDICT_DEFAULT)
    path = os.path.join(HERE, "predict_config.json")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["api_base"] = os.environ.get("MCP_API_BASE") or cfg["api_base"]
    cfg["model"] = os.environ.get("MCP_MODEL") or cfg["model"]
    key_env = cfg.get("api_key_env") or "DASHSCOPE_API_KEY"
    # 优先级：环境变量 > 同目录 api_key.txt > predict_config.json 的 api_key
    key = os.environ.get(key_env)
    if not key:
        key_path = os.path.join(HERE, "api_key.txt")
        if os.path.isfile(key_path):
            with open(key_path, encoding="utf-8") as f:
                key = f.read().strip()
    if not key:
        key = cfg.get("api_key")
    if not key:
        raise ToolError("未配置 API 密钥：在本目录建 api_key.txt 填入密钥，或设环境变量 %s" % key_env)
    cfg["api_key"] = key
    return cfg


def _data_uri(path):
    if not os.path.isfile(path):
        raise ToolError("图片不存在: %s" % path)
    mime = mimetypes.guess_type(path)[0] or ("image/jpeg" if path.lower().endswith((".jpg", ".jpeg")) else "image/png")
    with open(path, "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode("ascii"))


def _extract_json(text):
    if not isinstance(text, str) or not text.strip():
        raise ToolError("模型返回为空")
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        raise ToolError("模型返回里找不到 JSON，原文前 200 字: %s" % s[:200])
    try:
        return json.loads(s[a:b + 1])
    except json.JSONDecodeError as e:
        raise ToolError("模型返回的 JSON 非法: %s" % e.msg)


def _check_goal(g):
    required = ["subject", "target_center", "target_height_ratio", "view_angle", "camera_height"]
    if not isinstance(g, dict):
        raise ToolError("构图目标不是对象")
    miss = [k for k in required if k not in g]
    if miss:
        raise ToolError("构图目标缺字段: %s" % ", ".join(miss))
    if not isinstance(g["subject"], str) or not g["subject"].strip():
        raise ToolError("subject 必须是非空字符串")
    g["target_center"] = _strict_center(g["target_center"], "target_center")
    g["target_height_ratio"] = _strict_ratio(g["target_height_ratio"], "target_height_ratio")
    for k in ("view_angle", "camera_height"):
        if not isinstance(g[k], str) or not g[k].strip():
            raise ToolError("%s 必须是非空字符串" % k)
    return g


def predict(current, target, task=""):
    """双图推理，返回构图目标 dict。失败抛 ToolError（中文可读）。"""
    cfg = _predict_config()
    prompt = PREDICT_PROMPT + ("\n本轮任务：" + str(task) if task else "")
    payload = {"model": cfg["model"], "temperature": 0, "messages": [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": _data_uri(current)}},
        {"type": "image_url", "image_url": {"url": _data_uri(target)}},
    ]}]}
    req = urllib.request.Request(
        cfg["api_base"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["api_key"]},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("timeout", 60)) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise ToolError("模型服务 HTTP %s: %s" % (e.code, e.read().decode("utf-8", "ignore")[:300]))
    except urllib.error.URLError as e:
        raise ToolError("连不上模型服务: %s" % e.reason)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise ToolError("模型服务返回不是 JSON: %s" % body[:200])
    if "error" in data:
        raise ToolError("模型报错: %s" % json.dumps(data["error"], ensure_ascii=False)[:300])
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ToolError("响应里没有 choices/message/content")
    return _check_goal(_extract_json(content))


# ============================================================
# ② validate：动作校验（纯本地）
# ============================================================
MOTION_UNITS = {"truck": "scene_unit", "dolly": "scene_unit", "pedestal": "scene_unit",
                "pan": "degree", "tilt": "degree", "orbit": "degree"}
VALID_UNITS = {"scene_unit", "degree"}
DEFAULT_MAX_STEP = {"scene_unit": 2.0, "degree": 15.0}


def _seg_hits_box(p0, p1, center, half):
    """线段 p0->p1 是否与轴对齐盒子(center±half)相交。slab 法。"""
    t0, t1 = 0.0, 1.0
    for i in range(3):
        lo, hi = center[i] - half[i], center[i] + half[i]
        d = p1[i] - p0[i]
        if abs(d) < 1e-9:
            if p0[i] < lo or p0[i] > hi:
                return False
            continue
        ta, tb = (lo - p0[i]) / d, (hi - p0[i]) / d
        if ta > tb:
            ta, tb = tb, ta
        t0, t1 = max(t0, ta), min(t1, tb)
        if t0 > t1:
            return False
    return True


MANIFEST_PATH = os.path.join(HERE, "data", "manifest.csv")

# 2026-12-02（HK 复核第 5 条）：这四列是判定"能不能跑"的最小充分集合，缺一列就无法判定：
#   case_id      -> 主键，没了整个映射没意义
#   scene        -> 日志/返回里的场景名，也是人核对用的标签
#   scene_config -> 权威场景映射，缺了只能猜
#   availability -> 可执行性，缺了会被当成可执行（本轮修的就是这个洞）
MANIFEST_REQUIRED_COLUMNS = ("case_id", "scene", "scene_config", "availability")


def _case_scene_map():
    """从 data/manifest.csv 读 case_id -> {scene, scene_config, availability}。

    A 2026-12-02 决定：**manifest 的 scene_config 是正式测试用例的权威场景映射**。
    因此这里把原始行信息完整带出来，不再提前压成"场景名"，也不在缺列时猜。
    manifest 缺失或读不了直接抛 ToolError（正式用例不允许靠猜跑下去）。

    表头必须先校验（HK 2026-12-02 复核）：缺列时 DictReader 会把该列读成 None，
    旧代码 `if availability and ...` 于是把"缺列"当成"可执行"，等于放行了不可判定
    的用例。这里改成读表头就先拒绝，不去逐行猜。
    """
    if not os.path.isfile(MANIFEST_PATH):
        raise ToolError("找不到 manifest: %s；scene_config 是权威场景映射，缺文件不能猜" % MANIFEST_PATH)
    mapping = {}
    try:
        with open(MANIFEST_PATH, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            header = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
            if not header:
                raise ToolError("manifest 表头为空（%s）：无法确定列，拒绝加载" % MANIFEST_PATH)
            missing = [c for c in MANIFEST_REQUIRED_COLUMNS if c not in header]
            if missing:
                raise ToolError("manifest 缺必需列 %s（%s）；正式用例的可用性必须显式可判定，"
                                "不按缺省值放行" % ("/".join(missing), MANIFEST_PATH))
            for row in reader:
                cid = (row.get("case_id") or "").strip()
                if not cid:
                    continue
                # HK 2026-12-02 复核：重复 case_id 直接报错。
                # 旧行为是后一行覆盖前一行，等于悄悄换了场景配置还没人知道。
                if cid in mapping:
                    raise ToolError("manifest 里 case_id %r 重复出现（%s）；"
                                    "后一行会覆盖前一行、错误加载场景配置，拒绝继续"
                                    % (cid, MANIFEST_PATH))
                mapping[cid] = {
                    "scene": (row.get("scene") or "").strip(),
                    "scene_config": (row.get("scene_config") or "").strip(),
                    "availability": (row.get("availability") or "").strip(),
                }
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        raise ToolError("manifest 读取失败（%s）: %s" % (MANIFEST_PATH, e))
    return mapping


def _scene_config_path(raw):
    """把 manifest 的 scene_config（相对 data/ 或绝对路径）解析成实际路径，并限制在包内。"""
    p = str(raw).replace("\\", "/")
    if not os.path.isabs(p):
        p = os.path.join(HERE, "data", p)
    p = os.path.realpath(p)
    root = os.path.realpath(HERE)
    if not (p == root or p.startswith(root + os.sep)):
        raise ToolError("scene_config 指向包外路径，拒绝加载: %s" % raw)
    return p


def _resolve_scene(case_id):
    """按 case_id 解析场景，返回 (scene_dict, source)。

    A 2026-12-02 决定（第 5 条）：
      - 正式用例以 manifest 的 scene_config 为**唯一权威**映射；
      - 配置缺失 / 不可读 / 文件不存在 / availability 非 available，一律抛 ToolError；
      - 不再按目录名前缀猜场景，也不退回别的场景。

    只有 manifest 未登记的 ad-hoc 场景名（如 'simple'）才按 `scenes/<case_id>/scene.json`
    精确命中，source="exact"。找不到就报错，绝不返回空配置让调用方静默跳过校验。
    """
    base = os.path.join(HERE, "scenes")
    cid = _check_id(case_id, "case_id")

    def read(path, why):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise ToolError("%s 无法读取（%s）: %s" % (why, path, e))
        if not isinstance(data, dict):
            raise ToolError("%s 内容不是对象（%s）" % (why, path))
        return data

    entry = _case_scene_map().get(cid)
    if entry is not None:
        availability = str(entry.get("availability") or "").strip()
        # HK 2026-12-02 复核：必须等于 "available"，空值和缺列都不算可执行。
        # 旧写法 `if availability and availability != "available"` 会把空值放过去。
        if availability != "available":
            raise ToolError("case %s 在 manifest 中 availability=%r，必须为 'available' 才是可执行用例"
                            "（空值/缺列不放行，不静默跳过）" % (cid, availability))
        raw = (entry.get("scene_config") or "").strip()
        if not raw:
            raise ToolError("case %s 在 manifest 中缺 scene_config，无法确定场景；"
                            "正式用例必须显式配置，不按 scene 名或目录前缀猜" % cid)
        path = _scene_config_path(raw)
        if not os.path.isfile(path):
            raise ToolError("manifest 把 %s 映射到 %r，但配置文件不存在: %s" % (cid, raw, path))
        return read(path, "manifest 映射的场景"), "manifest"

    exact = os.path.join(base, cid, "scene.json")
    if os.path.isfile(exact):
        return read(exact, "场景目录"), "exact"

    raise ToolError("找不到 case %s 的场景配置：manifest 无此 case，scenes/%s/scene.json 也不存在"
                    % (cid, cid))


def _load_scene(case_id):
    """兼容旧调用：只返回场景 dict。配置缺失/错误抛 ToolError，不再返回 {}。"""
    return _resolve_scene(case_id)[0]


def _orbit(pose, action, scene):
    """Coach's world-Z rotation and track(-Z,Y), expressed in Blender XYZ radians.

    Cover each subarc with the chord plus its sagitta. This protects even
    obstacles between samples, including at large radius. The camera is a point.
    """
    def vector(raw, n=3):
        if not isinstance(raw, (list, tuple)) or len(raw) != n:
            raise ToolError("orbit: invalid vector")
        return [_strict_number(x, "orbit coordinate") for x in raw]

    if set(action) != {"name", "unit", "value"} or action["unit"] != "degree":
        raise ToolError("orbit: expected name, value, unit=degree only")
    cfg = scene["orbit"]
    limit = _strict_number(cfg["max_degrees"], "max_degrees")
    degrees = _strict_number(action["value"], "orbit")
    if not .1 <= abs(degrees) <= limit <= 120:
        raise ToolError("orbit: require 0.1 <= magnitude <= configured limit <= 120")
    if not isinstance(cfg.get("anchor_id"), str) or not cfg["anchor_id"].strip():
        raise ToolError("orbit: missing trusted anchor binding")
    ax, ay, az = vector(scene["anchor"])
    x, y, z = vector(pose["location"])
    vector(pose["rotation"])
    dx, dy = x-ax, y-ay
    r = math.hypot(dx, dy)
    if r <= 1e-6 or not math.isfinite(r) or not math.isfinite(z-az):
        raise ToolError("orbit: degenerate radius or position")
    bounds = [vector(scene["activity_bounds"][k], 2) for k in "xyz"]
    if not isinstance(scene["obstacles"], list) or not scene["obstacles"]:
        raise ToolError("orbit: missing obstacle proxies")
    theta = math.radians(degrees)
    segments = math.ceil(abs(degrees))
    pad = 2*r*math.sin(theta/(4*segments))**2 + 1e-8
    boxes = []
    for ob in scene["obstacles"]:
        center, half = vector(ob["center"]), vector(ob["half_size"])
        if min(half) < 0:
            raise ToolError("orbit: negative obstacle extent")
        boxes.append((center, [half[0]+pad, half[1]+pad, half[2]], ob.get("name")))
    previous = [x, y, z]
    for i in range(segments+1):
        t = theta*i/segments
        u = dx*math.cos(t) - dy*math.sin(t)
        v = dx*math.sin(t) + dy*math.cos(t)
        point = [ax+u, ay+v, z]
        for p, (lo, hi), margin in zip(point, bounds, (pad, pad, 0)):
            if not lo+margin <= p <= hi-margin:
                raise ToolError("orbit: arc outside activity bounds")
        if i:
            for center, half, name in boxes:
                if _seg_hits_box(previous, point, center, half):
                    raise ToolError("orbit: arc intersects %s" % name)
        previous = point
    return point, [math.atan2(r, z-az), 0., math.atan2(u, -v)]


def validate(base_id, action, scene=None, current_pose=None):
    """合法返回 {"ok":True,"reason":""}，非法返回 {"ok":False,"reason":"原因"}。

    校验顺序：动作名 -> 数值有限 -> 单位 -> 单步幅度 -> 场景配置 -> 活动区域 -> 碰撞。
    活动区域/碰撞用 current_pose（闭环中的实际当前位姿）算终点；不传时退回
    scene.start_pose（兼容旧调用）。

    A 2026-12-02 决定（第 5 条）：场景配置缺失或错误时**明确判不通过**，
    不静默跳过边界/碰撞校验。显式传入 scene 的调用（如自测）由调用方自担配置。
    """
    def no(reason):
        return {"ok": False, "reason": reason}
    if not isinstance(action, dict):
        return no("动作必须是对象")
    name = action.get("name")
    if name == "stop":
        return no("stop 是外层终止信号，只用于结束本轮，不是相机动作；不要传进 validate/step/preview")
    if not isinstance(name, str) or name not in MOTION_UNITS:
        return no("未知动作名 %r，只允许 %s, stop" % (name, ", ".join(sorted(MOTION_UNITS))))
    if "value" not in action:
        return no("动作 %s 缺 value" % name)
    try:
        v = _strict_number(action["value"], "value")
    except (ToolError, OverflowError) as e:
        return no(str(e))
    if "unit" not in action:
        return no("动作 %s 缺 unit；必须显式给 %s（A 2026-12-02 决定：不再按动作名兜底）"
                  % (name, MOTION_UNITS[name]))
    unit = action["unit"]
    if not isinstance(unit, str) or unit not in VALID_UNITS:
        return no("未知单位 %r" % unit)
    if unit != MOTION_UNITS[name]:
        return no("动作 %s 的单位应是 %s" % (name, MOTION_UNITS[name]))

    loaded = scene is None
    if loaded:
        try:
            scene, _scene_source = _resolve_scene(base_id)
        except ToolError as e:
            return no("场景配置缺失或错误，不能跳过边界/碰撞校验: %s" % e)
        missing = [k for k in ("activity_bounds", "obstacles") if k not in scene]
        if missing:
            return no("场景配置缺 %s，拒绝跳过边界/碰撞校验（无碰撞也要显式给空数组）"
                      % " / ".join(missing))
    if name == "orbit":
        try:
            _orbit(current_pose if current_pose is not None else scene["start_pose"], action, scene)
        except (ToolError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
            return no("orbit rejected: %s" % e)
        return {"ok": True, "reason": ""}
    limit = scene.get("max_step", DEFAULT_MAX_STEP).get(unit, DEFAULT_MAX_STEP[unit])
    if abs(v) > limit:
        return no("单步幅度 %s %s 超限（最大 %s）" % (v, unit, limit))

    # 闭环中必须用实际当前位姿；不传才用场景起点（向后兼容）
    start = current_pose or scene.get("start_pose")
    bounds = scene.get("activity_bounds")
    obstacles = scene.get("obstacles", [])
    if start and "location" in start and "rotation" in start and (bounds or obstacles):
        end_loc, _ = apply_action(start, action)
        p0 = [float(x) for x in start["location"]]
        p1 = [float(x) for x in end_loc]
        if bounds:
            for i, axis in enumerate("xyz"):
                lohi = bounds.get(axis)
                if not lohi:
                    continue
                if not (lohi[0] <= p1[i] <= lohi[1]):
                    return no("终点 %s=%.3f 超出活动范围 [%s, %s]" % (axis, p1[i], lohi[0], lohi[1]))
        for ob in obstacles:
            center, half = ob.get("center"), ob.get("half_size")
            if not (center and half):
                continue
            if _seg_hits_box(p0, p1, center, half):
                return no("路径穿过障碍 %s" % ob.get("name", "obstacle"))
    return {"ok": True, "reason": ""}


# ============================================================
# ③ score：相似度（需 Pillow）
# ============================================================
def score(frame, target):
    """返回 0~1 相似度，相同图片得 1。"""
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        raise ToolError("score 需要 Pillow，请先 pip install pillow")
    for label, p in (("frame", frame), ("target", target)):
        if not os.path.isfile(p):
            raise ToolError("%s 图片不存在: %s" % (label, p))
    a, b = Image.open(frame).convert("RGB"), Image.open(target).convert("RGB")
    if a.size != b.size:
        raise ToolError("两张图尺寸不一致: %s vs %s" % (a.size, b.size))
    stat = ImageStat.Stat(ImageChops.difference(a, b))
    mean_abs = sum(stat.mean) / len(stat.mean) / 255.0
    return round(1.0 - mean_abs, 4)


# ============================================================
# ④ reset / ⑤ step / ⑥ preview
# ============================================================
_ACTIVE_RUN_ID = None
_FRAME_SEQ = {}


def set_run_id(run_id):
    """设置当前 run 标识，后续 reset/step/preview 的图片名都会带上它。

    A 2026-12-02 决定：图片名必须能防覆盖 —— 序号从 1 开始，reset 也算在内，
    都用本次 run_id 作前缀。未设置时退回旧文件名（兼容老调用）。
    run_id 与 case_id 是两个独立标识：run_id 只进文件名/日志，不进场景解析。
    """
    global _ACTIVE_RUN_ID
    _ACTIVE_RUN_ID = _check_id(run_id, "run_id") if run_id else None
    _FRAME_SEQ.clear()
    return _ACTIVE_RUN_ID


def _max_index_in_dir(dirpath, prefix):
    """已有 <prefix>_NNNN.png 的最大序号；目录不可读按 0 处理。"""
    pat = re.compile(r"^%s_(\d+)\.png$" % re.escape(prefix), re.IGNORECASE)
    top = 0
    try:
        for name in os.listdir(dirpath):
            m = pat.match(name)
            if m:
                top = max(top, int(m.group(1)))
    except OSError:
        return 0
    return top


def _frame_name(kind, run_id=None, case_id=None, output_dir=None):
    """生成渲染文件名。有 run_id -> <run_id>_<kind>_[case_]0001.png；否则旧名 <kind>.png。

    output_dir 若指向本机可读目录，会先扫一遍已有文件，从最大序号 +1 继续，
    避免同一 run_id 重新起进程时把上一轮图片覆盖掉（A 第 4 条：不同轮次/候选/重复 reset
    都不能互相覆盖）。
    """
    rid = _check_id(run_id, "run_id") if run_id else _ACTIVE_RUN_ID
    if case_id:
        kind = "%s_%s" % (kind, _check_id(case_id, "case_id"))
    if not rid:
        return "%s.png" % kind
    key = (rid, kind)
    n = _FRAME_SEQ.get(key, 0)
    if output_dir and os.path.isdir(output_dir):
        n = max(n, _max_index_in_dir(output_dir, "%s_%s" % (rid, kind)))
    n += 1
    _FRAME_SEQ[key] = n
    return "%s_%s_%04d.png" % (rid, kind, n)


def _render_frame(kind, run_id=None, case_id=None, filename=None, output_dir=None):
    """请求渲染，返回 (服务端实际路径, 实际文件名)。

    A 2026-12-02 决定（第 4 条）：step / preview / reset 统一支持 filename / output_dir；
    HK 用返回值里的实际路径下载，**不要自己拼文件名**。
    因此这里拿不到 path 就直接报错，不用本地拼出来的名字顶替。
    """
    if filename:
        name = str(filename)
        if "/" in name or "\\" in name or name in (".", ".."):
            raise ToolError("filename 只接受文件名，目录请用 output_dir（实际 %r）" % filename)
    else:
        name = _frame_name(kind, run_id, case_id, output_dir=output_dir)
    args = {"filename": name}
    if output_dir:
        args["output_dir"] = str(output_dir)
    res = call_tool("render_image", args)
    if not isinstance(res, dict):
        raise ToolError("render_image 返回不是对象: %r" % (res,))
    path = res.get("path") or res.get("file") or res.get("output")
    if not path:
        raise ToolError("render_image 未返回实际图片路径（%r）；调用方不能靠拼文件名代替" % (res,))
    return path, name


def reset(case_id, render=True, run_id=None, filename=None, output_dir=None,
          allow_restore_pose=False):
    """复位到 case 的起始机位，返回画面路径、场景来源与位姿来源。

    场景统一经 _resolve_scene 解析：manifest 的 scene_config 是权威映射，
    配置缺失/错误直接抛 ToolError（A 2026-12-02 第 5 条：不静默退回其他场景）。

    有配置且含 start_pose -> 用配置起点，pose_source="scene"。
    配置缺失或没有 start_pose 时**默认报错**；只有显式传 allow_restore_pose=True，
    才退回旧存档 restore_pose(name=case_id)，此时 pose_source="restore_pose"。
    图片名带 run_id 与序号（reset 也计数），见 _frame_name。
    """
    cid = _check_id(case_id, "case_id")
    try:
        scene, scene_source = _resolve_scene(cid)
    except ToolError:
        if not allow_restore_pose:
            raise
        scene, scene_source = {}, "missing"

    pose = scene.get("start_pose") if isinstance(scene, dict) else None
    if not (isinstance(pose, dict) and "location" in pose and "rotation" in pose):
        pose = None
    if pose:
        _set_pose(pose)
        source = "scene"
    else:
        if not allow_restore_pose:
            raise ToolError("case %s 的场景配置没有 start_pose，无法复位；"
                            "如确需旧存档位姿，显式传 allow_restore_pose=True" % cid)
        call_tool("restore_pose", {"name": cid})
        source = "restore_pose"
    out = {"case_id": cid,
           "run_id": run_id or _ACTIVE_RUN_ID,
           "scene": scene.get("scene") if isinstance(scene, dict) else None,
           "scene_source": scene_source,
           "scene_loaded": bool(scene),
           "pose_source": source,
           "pose": pose,
           "frame": None,
           "frame_name": None}
    if render:
        out["frame"], out["frame_name"] = _render_frame("reset", run_id, cid, filename, output_dir)
    return out


def _mat_mul(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _mat_vec(M, v):
    return [sum(M[i][k] * v[k] for k in range(3)) for i in range(3)]


def _axis_rot(angle, axis):
    """绕单一坐标轴的 3x3 旋转矩阵。"""
    c, s = math.cos(angle), math.sin(angle)
    if axis == "x":
        return [[1, 0, 0], [0, c, -s], [0, s, c]]
    if axis == "y":
        return [[c, 0, s], [0, 1, 0], [-s, 0, c]]
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


def _euler_to_matrix(rot):
    """Blender XYZ 欧拉角 -> 旋转矩阵 R = Rz @ Ry @ Rx。"""
    rx, ry, rz = rot
    return _mat_mul(_axis_rot(rz, "z"), _mat_mul(_axis_rot(ry, "y"), _axis_rot(rx, "x")))


def _matrix_to_euler(M):
    """旋转矩阵 -> Blender XYZ 欧拉角（与 _euler_to_matrix 互逆）。"""
    ry = math.asin(max(-1.0, min(1.0, -M[2][0])))
    if abs(math.cos(ry)) > 1e-6:
        rx = math.atan2(M[2][1], M[2][2])
        rz = math.atan2(M[1][0], M[0][0])
    else:
        rx = math.atan2(-M[1][2], M[1][1])
        rz = 0.0
    return [rx, ry, rz]


def apply_action(pose, action, scene=None):
    """按摄影语义算新位姿。角度若以 degree 传入自动转弧度。

    坐标约定（与 A 对齐，写进 scene.json 的 axis_convention）：
      truck    沿相机局部 +X（画面右）平移——跟着相机朝向转
      dolly    沿相机局部 -Z（视线前方）平移——推近为正，跟着相机朝向转
      pedestal 沿世界 +Z 升降（A 确认保留世界轴）
      pan      绕世界 +Z 摇镜（保持水平）——正值相机左转、画面内容右移
      tilt     绕相机局部 +X 俯仰——跟着相机朝向转
    """
    if action.get("name") == "orbit":
        if scene is None:
            raise ToolError("orbit requires scene configuration")
        return _orbit(pose, action, scene)
    loc, rot = list(pose["location"]), list(pose["rotation"])
    unit = action.get("unit")
    if unit not in VALID_UNITS:
        raise ToolError("动作缺 unit 或单位非法（%r）；必须显式给 scene_unit / degree" % (unit,))
    value = _strict_number(action["value"], "value")
    if unit == "degree":
        value = math.radians(value)
    name = action["name"]

    R = _euler_to_matrix(rot)
    right = [R[0][0], R[1][0], R[2][0]]     # 相机局部 +X
    forward = [-R[0][2], -R[1][2], -R[2][2]]  # 相机局部 -Z（视线方向）

    if name == "pan":
        rot = _matrix_to_euler(_mat_mul(_axis_rot(value, "z"), R))
    elif name == "tilt":
        rot = _matrix_to_euler(_mat_mul(R, _axis_rot(value, "x")))
    elif name == "truck":
        loc = [loc[i] + value * right[i] for i in range(3)]
    elif name == "dolly":
        loc = [loc[i] + value * forward[i] for i in range(3)]
    elif name == "pedestal":
        loc[2] += value
    return loc, rot


def step(action, base_id="default", skip_validate=False, run_id=None,
         filename=None, output_dir=None):
    """正式执行动作并提交，返回 {"frame","frame_name","pose","case_id","run_id"}。

    失败契约（C7 已确认）：先设位姿、再请求渲染，**渲染失败不会回滚**。
    因此抛错时相机可能已经改变；调用方应读回 get_camera_pose 确认真实状态，
    让旧图与旧评分失效，不要假定"失败 = 没动"。

    stop 不接受（A 2026-12-02 决定：它只是外层终止信号，不进 step/preview）。
    base_id 用于解析场景做边界/碰撞校验；正式用例必须传，否则 validate 会因
    场景配置缺失而直接拒绝（不静默跳过碰撞校验）。
    图片名带 run_id 与序号；filename / output_dir 可显式指定，见 _render_frame。
    """
    if isinstance(action, dict) and action.get("name") == "stop":
        raise ToolError("stop 是外层终止信号，不要传进 step；本轮结束时调用方直接停止即可")
    before = get_camera_pose()
    orbit = isinstance(action, dict) and action.get("name") == "orbit"
    scene = _load_scene(base_id) if orbit else None
    if orbit or not skip_validate:
        v = validate(base_id, action, scene=scene, current_pose=before)
        if not v.get("ok"):
            raise ToolError("动作未通过校验: %s" % v["reason"])
    loc, rot = apply_action(before, action, scene)
    _set_pose({"location": loc, "rotation": rot})
    real = get_camera_pose()
    if orbit and not all(len(real[k]) == 3 and all(abs(a-b) <= 1e-5
                         for a, b in zip(real[k], expected))
                         for k, expected in (("location", loc), ("rotation", rot))):
        raise ToolError("orbit: pose readback mismatch after motion")
    frame, name = _render_frame("step", run_id, None, filename, output_dir)
    return {"frame": frame, "frame_name": name, "pose": real,
            "case_id": base_id, "run_id": run_id or _ACTIVE_RUN_ID}


def preview(base_id, action, target=None, skip_validate=False, run_id=None,
            filename=None, output_dir=None):
    """试拍，返回候选图和分数；无论成败都恢复基准位姿（不改正式状态）。

    stop 不接受（A 2026-12-02 决定：外层终止信号不进 preview）。
    图片名带 run_id 与序号；filename / output_dir 可显式指定，见 _render_frame。
    """
    if isinstance(action, dict) and action.get("name") == "stop":
        return {"ok": False, "reason": "stop 是外层终止信号，不要传进 preview"}
    if isinstance(action, dict) and action.get("name") == "orbit":
        return {"ok": False, "reason": "orbit requires an audited step, preview unavailable"}
    baseline = get_camera_pose()
    if not skip_validate:
        v = validate(base_id, action, current_pose=baseline)
        if not v.get("ok"):
            return {"ok": False, "reason": "动作未通过校验: %s" % v["reason"]}
    candidate, s, err, frame, name = None, None, None, None, None
    try:
        loc, rot = apply_action(baseline, action)
        candidate = {"location": loc, "rotation": rot}
        _set_pose(candidate)
        frame, name = _render_frame("preview", run_id, None, filename, output_dir)
        if target:
            s = score(frame, target)
    except ToolError as e:
        err = str(e)
    finally:
        _set_pose(baseline)  # 关键：一定恢复基准位姿
    if err and not frame:
        return {"ok": False, "reason": err, "case_id": base_id,
                "run_id": run_id or _ACTIVE_RUN_ID}
    return {"frame": frame, "frame_name": name, "pose": candidate, "score": s, "note": err,
            "case_id": base_id, "run_id": run_id or _ACTIVE_RUN_ID}


# ============================================================
# ⑦ goal_to_actions：构图目标 -> 摄影动作（翻译层）
# ============================================================
# v3.3 分项容差默认值（A/HK 2026-12-03 定稿）：位置用绝对容差（归一化坐标有绝对
# 尺度），大小用相对容差（比例量，0.05 绝对死区对 th≈0.28 等于 18% 相对误差——
# HK 真实闭环实测踩到的就是这个）。旧行为用显式参数复现：center_tol=0.05、
# size_tol_abs=0.05、size_tol_rel=0。
DEFAULT_CENTER_TOL = 0.02
DEFAULT_SIZE_TOL_REL = 0.08
DEFAULT_SIZE_TOL_ABS = 0.01
# ch 低于该值视为"主体不可测"，dolly 死拍式显式拒绝（HK 2026-12-03：不用 epsilon
# 伪装成真实主体测量）。只拦 dolly，不误拦 pan/tilt。
CH_MIN = 0.02

# 自适应步长参数默认值（HK 相机响应数据回标，2026-12-03 定稿为本场景试验候选）：
#   pan/tilt 响应不随状态变（局部逆响应 49.5°/45.1°每占比，K 取其 91%/93%）；
#   dolly 响应 ∝ ch²（针孔模型 r≈H·f/d 的推论，E 组 10 条拟合 c 均值 0.35279、
#   过原点最小二乘 0.35539），死拍式 S·|dh|/(c·ch²)，S=0.9 每轮修正 90% 误差。
# dolly_max 默认 0.5 = v3.2 行为（定位：末端细调 + 容差修复）；大误差效率走显式
# 参数（HK 下一批实验批准 1.0/1.5/2.0 后另行确认），"场景许可的上限 ≠ 默认采用的上限"。
_STEP_POLICY_DEFAULTS = {
    "mode": "adaptive",
    "k_pan": 45.0, "k_tilt": 42.0,          # degree / 占比
    "dolly_c": 0.35, "dolly_s": 0.9,        # 占比²·场景单位口径，见 §6.1 提案
    "pan_min": 1.0, "pan_max": 5.0,         # degree
    "tilt_min": 1.0, "tilt_max": 5.0,       # degree
    "dolly_min": 0.05, "dolly_max": 0.5,    # scene_unit
    "ch_min": CH_MIN,
}


def _strict_pos_number(v, name):
    """有限严格正数（bool/str/NaN/inf/<=0 一律拒绝），返回 float。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError("%s 必须是正数（不接受布尔/字符串），实际 %r(%s)"
                        % (name, v, type(v).__name__))
    v = float(v)
    if not math.isfinite(v) or v <= 0:
        raise ToolError("%s 必须是有限正数，实际 %r" % (name, v))
    return v


def _strict_tol(v, name, upper):
    """容差参数：有限数值、0 <= v < upper，bool/str/NaN/inf 拒绝。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError("%s 必须是数值（不接受布尔/字符串），实际 %r(%s)"
                        % (name, v, type(v).__name__))
    v = float(v)
    if not math.isfinite(v) or v < 0 or v >= upper:
        raise ToolError("%s 必须在 [0, %s) 内，实际 %r" % (name, upper, v))
    return v


def _clamp_round(prop, lo, hi):
    """v3.3 步长唯一出口：先 max 后 min 夹紧（顺序唯一），三位小数舍入后**再查一次
    上下界**（HK 2026-12-03：0.5006 舍入成 0.501 会越界），最后护栏保证不为 0 且
    不低于 lo。cap-to-error 已在 v3 删除——自适应公式下比例步=S·cap 恒小于 cap，
    cap 数学上空洞（HK 复核指出，已核实）；防过冲由 S<1 + 状态相关增益 + 容差停机
    三重机制承担，限幅降低风险但不保证无过冲。"""
    v = min(max(prop, lo), hi)
    v = round(v, 3)
    if v > hi:
        v = hi
    if v < lo:
        v = lo
    if v == 0:
        v = lo
    return v


def goal_to_actions(goal, current_center=None, current_height_ratio=None, max_actions=3,
                    explain=False, center_tol=None, size_tol_rel=None, size_tol_abs=None,
                    step_policy=None):
    """把 predict 输出的构图目标翻译成一组摄影动作。

    思路：VLM 只描述"想要的画面"（主体在哪、多大），不直接给相机坐标。
    这里比较当前值与目标值的差，按摄影语义选动作：
      - 主体水平位置偏了 -> pan（转镜头，改朝向）
      - 主体占画面高度不对 -> dolly（推近/拉远）
      - 主体竖直位置偏了 -> tilt（俯仰）

    坐标约定（与 A/HK 确认）：图像归一化坐标，左上原点，X 向右，Y 向下，范围 0~1。
    target_height_ratio = 主体包围盒高度 / 图像高度（0~1）。

    分项容差（v3.3，HK 2026-12-03 定稿）：
      - 位置 satisfied：|dx|、|dy| <= center_tol（默认 0.02，绝对，归一化坐标有绝对尺度）
      - 大小 satisfied：|dh| <= max(size_tol_abs, size_tol_rel * th)
        （默认 0.01 / 0.08，相对目标占比——小主体自动收紧）
      旧 v3.2 行为复现：center_tol=0.05, size_tol_abs=0.05, size_tol_rel=0。

    步长（step_policy，可选 dict，v3.3）：
      - mode="adaptive"（默认）：pan/tilt 常数增益（k_pan=45/k_tilt=42 度每占比），
        dolly 状态相关死拍式 S·|dh|/(c·ch²)（c=0.35 本场景标定，S=0.9）；
        输出 = round(clamp(prop, min, max), 3) 后再查一次上下界（舍入护栏）。
      - mode="fixed"：v3.2 步长（pan/tilt ±5°、dolly ±0.5），用于 G1/G3 对照组。
      - dolly_max 默认 0.5（定位末端细调）；大误差效率实验需显式传更大值。
      全部键：mode/k_pan/k_tilt/dolly_c/dolly_s/pan_min/pan_max/tilt_min/tilt_max/
      dolly_min/dolly_max/ch_min；非法键或非法值（bool/str/NaN/inf/<=0、S>1、
      min>max）一律 invalid。
      非有限中间结果（HK 2026-12-09 V33-1）：自适应 dolly 的分母若下溢为 0 或
      中间结果溢出为 inf/NaN，整次 invalid，绝不截断伪装成 ok。
      ch_min 允许下调（v3.3r2 V33-2 裁定）：低于默认 0.02 时死拍式无标定数据
      支撑，精度风险由调用方承担；工具层只拦真正不可计算的情形（下溢/非有限）。

    ch=0 边界（HK 2026-12-03 定稿）：ch 属于合法输入（0~1），但 dolly 死拍式会除零。
    仅当 dolly 需要出动作（|dh| 超容差）且 ch < ch_min（默认 0.02）时整次调用
    invalid，报错写明低于最小可测主体高度；dolly 不需要时不误拦 pan/tilt。

    参数：
      goal: 构图目标 dict。HK 的 VLM 适配层可在一次调用里同时输出当前+目标构图，
            支持字段 current_center / current_height_ratio / target_center / target_height_ratio。
      current_center / current_height_ratio: 显式传入的当前构图，优先级高于 goal 内字段；
                      都没有才默认 [0.5,0.5] / 0.5（仅兼容旧调用，闭环中应由 HK 传入）。
      max_actions: 最多返回几个动作
      explain: True 时返回 {"status","actions","reason"}，status 四种：
               ok(有动作) / satisfied(容差内已满足) / invalid(字段形状、类型或数值错误)
               / unsupported(缺目标构图字段，本工具无法表达该任务)。
      center_tol / size_tol_rel / size_tol_abs: 可选，覆盖默认容差；非法值 invalid。
      step_policy: 可选 dict，见上；非法键值 invalid。
    返回：默认模式返回 [{"name","value","unit","why"}, ...]；
          satisfied 与 unsupported 返回 []（兼容旧接口），invalid 抛 ToolError。
          explain=True 时一律返回 dict，不抛异常。
    """
    def invalid(msg):
        if explain:
            return {"status": "invalid", "actions": [], "reason": msg}
        raise ToolError(msg)

    def unsupported(msg):
        # 无法表达本工具目标的任务：explain 模式给出 unsupported 状态；
        # 默认 list 模式沿用旧行为返回 []（旧接口没有状态位）
        if explain:
            return {"status": "unsupported", "actions": [], "reason": msg}
        return []

    if not isinstance(goal, dict):
        return invalid("goal 必须是对象")
    # 支持任务检查：至少要给出目标构图之一
    if "target_center" not in goal and "target_height_ratio" not in goal:
        return unsupported("不支持的任务：goal 缺 target_center/target_height_ratio，无法翻译")
    # max_actions 预算校验（C1 + A 2026-12-02 纠正 + HK 2026-12-02 复核）：
    # 不用 int() 截断——1.5 会被吃掉小数，True / "2" 也能蒙混过关，inf 会直接抛异常。
    # HK 侧只接受 int，所以这里也只接受 int：bool 排除，float 一律 invalid
    # （含 2.0 —— 值虽相等但类型不是 int，两边口径要一致，宁可显式拒绝）。
    if isinstance(max_actions, bool) or not isinstance(max_actions, int):
        return invalid("max_actions 必须是 int 正整数（不接受 bool / float（含 2.0）/ 字符串），实际 %r(%s)"
                       % (max_actions, type(max_actions).__name__))
    ma = max_actions
    if ma <= 0:
        return invalid("max_actions 必须 >= 1；预算为 0 不等于构图满足")

    # 分项容差（v3.3）：显式参数 > 默认值；非法值 invalid
    try:
        ctol = _strict_tol(DEFAULT_CENTER_TOL if center_tol is None else center_tol,
                           "center_tol", 0.5)
        stol_rel = _strict_tol(DEFAULT_SIZE_TOL_REL if size_tol_rel is None else size_tol_rel,
                               "size_tol_rel", 1.0)
        stol_abs = _strict_tol(DEFAULT_SIZE_TOL_ABS if size_tol_abs is None else size_tol_abs,
                               "size_tol_abs", 0.5)
    except ToolError as e:
        return invalid(str(e))

    # 步长策略（v3.3）：非法键或非法值一律 invalid
    sp = dict(_STEP_POLICY_DEFAULTS)
    if step_policy is not None:
        if not isinstance(step_policy, dict):
            return invalid("step_policy 必须是对象，实际 %s" % type(step_policy).__name__)
        unknown = set(step_policy) - set(_STEP_POLICY_DEFAULTS)
        if unknown:
            return invalid("step_policy 含未知键 %s，只允许 %s"
                           % (sorted(unknown), ", ".join(sorted(_STEP_POLICY_DEFAULTS))))
        try:
            mode = step_policy.get("mode", "adaptive")
            if mode not in ("fixed", "adaptive"):
                raise ToolError("step_policy.mode 只允许 'fixed'/'adaptive'，实际 %r" % (mode,))
            sp["mode"] = mode
            for k in ("k_pan", "k_tilt", "dolly_c", "dolly_s", "pan_min", "pan_max",
                      "tilt_min", "tilt_max", "dolly_min", "dolly_max", "ch_min"):
                if k in step_policy:
                    sp[k] = _strict_pos_number(step_policy[k], "step_policy.%s" % k)
        except ToolError as e:
            return invalid(str(e))
        if sp["dolly_s"] > 1.0:
            return invalid("step_policy.dolly_s 必须在 (0, 1] 内（每轮修正比例），实际 %s" % sp["dolly_s"])
        for lo_k, hi_k, unit in (("pan_min", "pan_max", "pan"),
                                 ("tilt_min", "tilt_max", "tilt"),
                                 ("dolly_min", "dolly_max", "dolly")):
            if sp[lo_k] > sp[hi_k]:
                return invalid("step_policy.%s（%s）不能大于 %s（%s）"
                               % (lo_k, sp[lo_k], hi_k, sp[hi_k]))

    try:
        c = _strict_center(goal.get("target_center", [0.5, 0.5]), "target_center")
        th = _strict_ratio(goal.get("target_height_ratio", 0.5), "target_height_ratio")
    except ToolError as e:
        return invalid(str(e))
    tx, ty = c

    # 当前构图：显式参数 > goal 内字段 > 默认值
    cc = current_center if current_center is not None else goal.get("current_center")
    ch_raw = current_height_ratio if current_height_ratio is not None else goal.get("current_height_ratio")
    try:
        cx, cy = _strict_center([0.5, 0.5] if cc is None else cc, "current_center")
        ch = _strict_ratio(0.5 if ch_raw is None else ch_raw, "current_height_ratio")
    except ToolError as e:
        return invalid(str(e))

    # 分项容差判定（FLOAT_EPS 挡 0.55-0.50=0.050000000000000044 这类尾数误差）
    eps = FLOAT_EPS
    size_tol = max(stol_abs, stol_rel * float(th))
    dx = tx - float(cx)
    dy = ty - float(cy)
    dh = th - float(ch)
    dx_ok = abs(dx) <= ctol + eps
    dy_ok = abs(dy) <= ctol + eps
    dh_ok = abs(dh) <= size_tol + eps

    adaptive = sp["mode"] == "adaptive"
    if adaptive and not dh_ok and float(ch) < sp["ch_min"]:
        # HK 2026-12-03 定稿：显式 invalid，不用 epsilon 伪装成真实主体测量；
        # 只拦 dolly，dolly 不需要时不误拦 pan/tilt。
        return invalid("dolly 需要出动作但 ch=%.3f 低于最小可测主体高度 %.2f（ch_min），"
                       "dolly 死拍式不可计算；请确认主体检测有效" % (ch, sp["ch_min"]))

    actions = []

    # 水平：目标主体在画面偏右 -> 相机左转(pan +)让内容右移；偏左 -> pan -
    if not dx_ok:
        if adaptive:
            val = _clamp_round(sp["k_pan"] * abs(dx), sp["pan_min"], sp["pan_max"])
            why = "主体水平偏差 %.3f，自适应步长 %.3f°（增益 %.0f°/占比）" % (dx, val, sp["k_pan"])
        else:
            val = 5.0
            why = "主体水平偏差 %.3f，固定步长 5.0°" % dx
        actions.append({"name": "pan", "value": val if dx > 0 else -val,
                        "unit": "degree", "why": why})

    # 尺寸：目标占比更大 -> 推近(dolly +)；更小 -> 拉远(dolly -)
    if not dh_ok:
        if adaptive:
            # 响应 ∝ ch²（针孔模型），死拍式；ch ≥ ch_min 已保证 ch > 0，但极端
            # 系数仍可破坏除法（HK 2026-12-09 V33-1）：dolly_c=5e-324 时分母
            # c·ch² 下溢为 0，裸除法抛 ZeroDivisionError（explain=True 也崩）；
            # dolly_c=1e-320 时分母落在最小非规格化数上，结果溢出为 inf，被
            # _clamp_round 截成 dolly_max 而返回 ok——把无意义步长当正常输出。
            # 按定稿约定"非有限中间结果 invalid"：分母、中间结果各查一道，显式
            # invalid，不做截断伪装。pan/tilt 无除法且 |dx|、|dy| ≤ 1、增益有限，
            # 乘积不可能超过 float 上限，无需同款检查。
            denom = sp["dolly_c"] * float(ch) * float(ch)
            if not math.isfinite(denom) or denom <= 0.0:
                return invalid("dolly 死拍式分母下溢为 0 或非有限（dolly_c=%r, ch=%.6f），"
                               "按约定转 invalid；请检查 step_policy.dolly_c 量级"
                               % (sp["dolly_c"], ch))
            prop = sp["dolly_s"] * abs(dh) / denom
            if not math.isfinite(prop):
                return invalid("dolly 死拍式中间结果非有限（S=%r, |dh|=%.6f, 分母=%r → %r），"
                               "按约定转 invalid" % (sp["dolly_s"], abs(dh), denom, prop))
            val = _clamp_round(prop, sp["dolly_min"], sp["dolly_max"])
        else:
            val = 0.5
        actions.append({"name": "dolly", "value": val if dh > 0 else -val,
                        "unit": "scene_unit",
                        "why": ("主体高度占比偏差 %.3f（容差 %.3f），自适应步长 %.3f unit"
                                "（死拍式 S=%.2f·|dh|/(%.2f·ch²)）"
                                % (dh, size_tol, val, sp["dolly_s"], sp["dolly_c"])) if adaptive
                        else "主体高度占比偏差 %.3f，dolly 固定步长 0.5 调整远近" % dh})

    # 竖直：目标主体在画面偏上 -> 相机抬头(tilt +)让内容下移；偏下 -> tilt -
    if not dy_ok:
        if adaptive:
            val = _clamp_round(sp["k_tilt"] * abs(dy), sp["tilt_min"], sp["tilt_max"])
        else:
            val = 5.0
        actions.append({"name": "tilt", "value": val if dy > 0 else -val,
                        "unit": "degree",
                        "why": ("主体竖直偏差 %.3f，自适应步长 %.3f°（增益 %.0f°/占比）"
                                % (dy, val, sp["k_tilt"])) if adaptive
                        else "主体竖直偏差 %.3f，tilt 固定步长 5.0°" % dy})

    actions = actions[:ma]
    if explain:
        if not actions:
            return {"status": "satisfied", "actions": [],
                    "reason": "构图已在分项容差内（center %.3f / size %.3f），无需移动"
                              % (ctol, size_tol)}
        return {"status": "ok", "actions": actions, "reason": ""}
    return actions


# ============================================================
# ⑧ 逐步日志：事件写入 + 轨迹导出
# ============================================================
class RunLogger:
    """记录一轮 Agent 运行的事件与轨迹。

    轨迹(trajectory)只记真实提交的相机状态(step)，候选试拍(preview)单列到 candidates。
    A 2026-12-02 决定（第 5 条）：case_id 与 run_id 严格区分，每条日志都带
    run_id + case_id + scene，便于按用例回放；scene 来自 manifest 的权威映射。
    """
    def __init__(self, run_id=None, base_dir=None, case_id=None, scene=None):
        self.run_id = _check_id(run_id, "run_id") if run_id else time.strftime("run_%Y%m%d_%H%M%S")
        self.case_id = _check_id(case_id, "case_id") if case_id else None
        self.scene = scene
        self.dir = os.path.join(base_dir or os.path.join(HERE, "runs"), self.run_id)
        os.makedirs(self.dir, exist_ok=True)
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self.traj_path = os.path.join(self.dir, "trajectory.json")
        self.cand_path = os.path.join(self.dir, "candidates.jsonl")
        self.committed = []

    def set_case(self, case_id, scene=None):
        """补挂用例上下文（日志后续记录自动带上）。"""
        self.case_id = _check_id(case_id, "case_id")
        if scene is not None:
            self.scene = scene
        return self.case_id

    def log(self, event, **fields):
        rec = {"ts": round(time.time(), 3), "event": event, "run_id": self.run_id}
        if self.case_id:
            rec["case_id"] = self.case_id
        if self.scene:
            rec["scene"] = self.scene
        rec.update(fields)
        with open(self.events_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def record_committed(self, pose, note=None):
        """只由真实提交(step)后的相机状态生成轨迹。"""
        rec = {"ts": round(time.time(), 3), "location": list(pose["location"]),
               "rotation": list(pose["rotation"])}
        if note:
            rec["note"] = note
        self.committed.append(rec)
        self.log("step_committed", **rec)

    def record_candidate(self, pose, score=None, note=None):
        """候选试拍单列，不进正式轨迹。"""
        rec = {"ts": round(time.time(), 3), "location": list(pose["location"]),
               "rotation": list(pose["rotation"])}
        if score is not None:
            rec["score"] = score
        if note:
            rec["note"] = note
        with open(self.cand_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.log("preview_candidate", **rec)

    def finish(self):
        with open(self.traj_path, "w", encoding="utf-8") as f:
            json.dump({"run_id": self.run_id, "case_id": self.case_id, "scene": self.scene,
                       "steps": self.committed}, f, ensure_ascii=False, indent=2)
        self.log("finish", steps=len(self.committed))
        return {"dir": self.dir, "trajectory": self.traj_path, "steps": len(self.committed),
                "run_id": self.run_id, "case_id": self.case_id, "scene": self.scene}


# ============================================================
# ⑨ 最小脚本运行器：受限环境跑 Agent 临时脚本
# ============================================================
def _safe_globals(logger, materials=None, preview_calls=None, max_previews=3):
    """给临时脚本的受限全局：只暴露本次材料和必要的预览/评分接口。"""
    remaining = preview_calls if preview_calls is not None else {"left": max_previews}

    def guarded_preview(base_id, action, target=None):
        if remaining["left"] <= 0:
            raise ToolError("试拍次数超限（最多 %d 次）" % max_previews)
        remaining["left"] -= 1
        logger.log("runner_preview", base_id=base_id, action=action, left=remaining["left"])
        r = preview(base_id, action, target)
        if r.get("pose"):
            logger.record_candidate(r["pose"], score=r.get("score"))
        return r

    def guarded_step(action, base_id="default"):
        logger.log("runner_step", base_id=base_id, action=action)
        r = step(action, base_id)
        if r.get("pose"):
            logger.record_committed(r["pose"])
        return r

    def guarded_score(frame, target):
        logger.log("runner_score", frame=frame, target=target)
        return score(frame, target)

    return {
        "__builtins__": {"print": print, "len": len, "range": range, "float": float,
                         "int": int, "str": str, "bool": bool, "dict": dict, "list": list,
                         "Exception": Exception, "ValueError": ValueError, "ToolError": ToolError},
        "json": json, "math": math,
        "predict": predict, "validate": validate, "goal_to_actions": goal_to_actions,
        "preview": guarded_preview, "step": guarded_step, "score": guarded_score,
        "get_camera_pose": get_camera_pose, "materials": materials or {},
        "log": logger.log,
    }


# A 2026-12-02 决定（第 6 条）：scripted 路径暂不启用，不阻塞 basic 闭环。
# 代码保留，默认关闭；确需调试时设环境变量 LMH_ENABLE_SCRIPTED=1 显式打开。
_SCRIPTED_ENABLED = os.environ.get("LMH_ENABLE_SCRIPTED", "").strip().lower() in ("1", "true", "yes")


def run_temp_script(code, run_id=None, materials=None, max_previews=3, timeout_sec=30,
                    allowed_dir=None, case_id=None, scene=None):
    """在受信任前提下跑一段临时脚本，返回可读结果；失败返回原因并保留源码。

    **默认关闭**（A 2026-12-02 第 6 条：scripted 路径暂不启用，不阻塞 basic 闭环）。
    需要调试时设环境变量 LMH_ENABLE_SCRIPTED=1，或直接改本模块的 _SCRIPTED_ENABLED。

    定位（C4 已确认）：这是**受信任脚本原型**，不是安全沙箱。实际生效的限制只有两项：
      - max_previews：试拍次数，硬性拦截（guarded_preview 计数）；
      - timeout_sec：**事后判定**。exec 是同步的，跑完才比较耗时，
        所以无法中断无限循环，只能把这一轮标记为超时失败（按第 6 条不做硬超时）。
    allowed_dir（A 2026-12-02 决定：保留并落实目录约束，但不宣称安全沙箱）：
      传入后，本轮的 run 目录建在 allowed_dir 下，源码与日志都写在该目录内；
      并且会校验最终路径确实落在 allowed_dir 里，越界直接抛 ToolError。
      这只约束"写哪里"，不拦截脚本读文件、发网络请求或调 MCP，因此**不是安全沙箱**。
    脚本失败时源码保留在 run 目录。
    """
    if not _SCRIPTED_ENABLED:
        raise ToolError("scripted 路径按 2026-12-02 约定暂不启用（basic 闭环不依赖它）；"
                        "如确需调试，设环境变量 LMH_ENABLE_SCRIPTED=1 后再调用")
    base_dir = os.path.join(HERE, "runs")
    if allowed_dir:
        allow = os.path.realpath(allowed_dir)
        if not os.path.isdir(allow):
            raise ToolError("allowed_dir 不存在或不是目录: %s" % allowed_dir)
        base_dir = allow
    logger = RunLogger(run_id, base_dir=base_dir, case_id=case_id, scene=scene)
    if allowed_dir:
        real = os.path.realpath(logger.dir)
        if not (real == os.path.realpath(allowed_dir)
                or real.startswith(os.path.realpath(allowed_dir) + os.sep)):
            raise ToolError("run 目录 %s 不在 allowed_dir %s 内" % (real, allowed_dir))
    set_run_id(logger.run_id)
    src = os.path.join(logger.dir, "temp_script.py")
    with open(src, "w", encoding="utf-8") as f:
        f.write(code)
    logger.log("runner_start", max_previews=max_previews, timeout_sec=timeout_sec, source=src)
    g = _safe_globals(logger, materials, max_previews=max_previews)
    out = []
    real_print = g["__builtins__"]["print"]
    def cap(*a, **kw):
        out.append(" ".join(str(x) for x in a))
        real_print(*a, **kw)
    g["__builtins__"] = dict(g["__builtins__"])
    g["__builtins__"]["print"] = cap
    started = time.time()
    try:
        exec(compile(code, src, "exec"), g)
        ok, err = True, None
    except Exception as e:
        ok, err = False, "%s: %s" % (type(e).__name__, e)
    elapsed = round(time.time() - started, 3)
    if elapsed > timeout_sec:
        ok, err = False, "运行超时（%.2fs > %ss）" % (elapsed, timeout_sec)
    logger.log("runner_end", ok=ok, elapsed=elapsed, error=err)
    summary = logger.finish()
    return {"ok": ok, "error": err, "stdout": "\n".join(out),
            "source": src, "elapsed": elapsed, **summary}


# ============================================================
# 命令行入口
# ============================================================
if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    cmd = sys.argv[1]
    try:
        if cmd == "predict":
            print(json.dumps(predict(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else ""),
                             ensure_ascii=False, indent=2))
        elif cmd == "goal_to_actions":
            # 用法: goal_to_actions '<构图目标JSON>' [当前位置x,y] [当前占比]
            goal = json.loads(sys.argv[2])
            cc = [float(x) for x in sys.argv[3].split(",")] if len(sys.argv) > 3 else None
            ch = float(sys.argv[4]) if len(sys.argv) > 4 else None
            print(json.dumps(goal_to_actions(goal, cc, ch), ensure_ascii=False, indent=2))
        elif cmd == "validate":
            tests = [
                ("合法",   "simple", {"name": "truck", "value": 0.5, "unit": "scene_unit"}),
                ("超步长", "simple", {"name": "pan", "value": 30, "unit": "degree"}),
                ("stop拒绝", "simple", {"name": "stop"}),
                ("越界",   "simple", {"name": "truck", "value": 2, "unit": "scene_unit"},
                 {"start_pose": {"location": [9, -6, 4], "rotation": [0, 0, 0]},
                  "activity_bounds": {"x": [-10, 10], "y": [-10, 10], "z": [0, 8]}}),
                # 穿箱：起点(0.5,2,1) 沿 truck(相机+X) 走到 (2.5,2,1)，直线穿过中心(2,2,1)的箱子
                ("穿箱",   "simple", {"name": "truck", "value": 2, "unit": "scene_unit"},
                 {"start_pose": {"location": [0.5, 2, 1], "rotation": [0, 0, 0]},
                  "activity_bounds": {"x": [-10, 10], "y": [-10, 10], "z": [0, 8]},
                  "obstacles": [{"name": "Box_Obstacle", "center": [2, 2, 1], "half_size": [1, 1, 1]}]}),
            ]
            for item in tests:
                label, cid, act = item[0], item[1], item[2]
                sc = item[3] if len(item) > 3 else None
                print("%-6s -> %s" % (label, validate(cid, act, scene=sc)))
        elif cmd == "score":
            print("score =", score(sys.argv[2], sys.argv[3]))
        elif cmd == "reset":
            print(json.dumps(reset(sys.argv[2]), ensure_ascii=False))
        elif cmd in ("step", "preview"):
            # 支持两种传参，避免 PowerShell 吃双引号的坑：
            #   方式A(推荐)： step pan 5 degree [case_id]
            #   方式B：       step '{"name":"pan","value":5,"unit":"degree"}' [case_id]
            if sys.argv[2].strip().startswith("{"):
                action = json.loads(sys.argv[2])
                rest = sys.argv[3:]
            else:
                if len(sys.argv) < 5:
                    raise ToolError("缺 unit，用法: %s <动作名> <值> <scene_unit|degree> [case_id]" % cmd)
                action = {"name": sys.argv[2], "value": float(sys.argv[3]),
                          "unit": sys.argv[4]}
                rest = sys.argv[5:]
            cid = rest[0] if rest else "default"
            if cmd == "step":
                print(json.dumps(step(action, cid), ensure_ascii=False))
            else:
                print(json.dumps(preview(cid, action, rest[1] if len(rest) > 1 else None), ensure_ascii=False))
        elif cmd == "logger_demo":
            # 日志自测：不依赖 MCP，模拟事件/候选/提交，导出轨迹
            lg = RunLogger("demo_" + time.strftime("%H%M%S"))
            lg.log("round", n=1)
            base = [7.36, -6.93, 4.96]
            lg.record_candidate({"location": [8, -6, 5], "rotation": [1.1, 0, 0.9]}, score=0.7)
            lg.record_committed({"location": base, "rotation": [1.1, 0, 0.9]})
            print(json.dumps(lg.finish(), ensure_ascii=False, indent=2))
        elif cmd == "run_script":
            # 运行临时脚本： python agent_tools.py run_script <代码文件路径> [run_id]
            with open(sys.argv[2], encoding="utf-8") as f:
                code = f.read()
            print(json.dumps(run_temp_script(code, run_id=sys.argv[3] if len(sys.argv) > 3 else None),
                             ensure_ascii=False, indent=2))
        else:
            print("未知命令:", cmd)
            sys.exit(2)
    except ToolError as e:
        print("失败:", e, file=sys.stderr)
        sys.exit(1)
