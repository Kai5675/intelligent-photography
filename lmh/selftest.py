# -*- coding: utf-8 -*-
"""LMH 工具本地自测：不连 MCP、不改远端，纯本地断言。

覆盖范围：
  - A1/A2：case 映射、goal_to_actions 的 explain 四状态
  - A 2026-12-02 的 7 条剩余约定：严格数值 / max_actions / unit 与 stop /
    图片命名与 filename·output_dir / case_id·run_id 与日志 / allowed_dir 与 scripted 关闭 /
    数据缺口只作声明
"""
import csv
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_tools as T  # noqa: E402

CALLS = []
NO_PATH = {"on": False}


def fake_call_tool(name, arguments=None):
    CALLS.append((name, dict(arguments or {})))
    if name == "get_camera_pose":
        return {"location": [7.36, -6.93, 4.96], "rotation": [1.1, 0.0, 0.9]}
    if name == "render_image":
        if NO_PATH["on"]:
            return {"ok": True}
        args = arguments or {}
        fn = args.get("filename")
        od = args.get("output_dir")
        return {"path": ("%s/%s" % (od, fn)) if od else "D:/fake/%s" % fn}
    return {"ok": True}


T.call_tool = fake_call_tool

ok = 0
bad = 0
TMP = tempfile.mkdtemp(prefix="lmh_selftest_")


def check(label, cond, detail=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS  %-46s %s" % (label, detail))
    else:
        bad += 1
        print("  FAIL  %-46s %s" % (label, detail))


def expect_error(label, fn, must_contain=""):
    try:
        fn()
    except T.ToolError as e:
        hit = (must_contain in str(e)) if must_contain else True
        check(label, hit, "-> %s" % str(e)[:46])
        return
    except Exception as e:  # noqa: BLE001
        check(label, False, "-> 抛了非 ToolError: %r" % (e,))
        return
    check(label, False, "-> 没抛")


print("=" * 78)
print("【A1-1】manifest 全部有效 case 都能解析到 start_pose")
print("=" * 78)
for cid in ("simple_near_001", "simple_far_001", "stop_001",
            "complex_near_001", "complex_far_001"):
    s = T._load_scene(cid)
    hit = bool(s.get("start_pose", {}).get("location"))
    check(cid, hit, "-> %s" % (s.get("start_pose", {}).get("location") if s else "{}"))

print("\n【A1-2】非可执行 case 明确报错（不再返回空配置）")
print("=" * 78)
expect_error("api_connect_001 占位用例报错", lambda: T._load_scene("api_connect_001"),
             "availability")
expect_error("D4_temp_1126 无配置报错", lambda: T._load_scene("D4_temp_1126"),
             "找不到")
expect_error("default 无配置报错", lambda: T._load_scene("default"), "找不到")

print("\n" + "=" * 78)
print("【A1-3】reset 走 manifest 映射；旧存档只在显式允许时使用")
print("=" * 78)
CALLS.clear()
r = T.reset("stop_001", render=False)
names = [c[0] for c in CALLS]
check("reset('stop_001') 未调用 restore_pose", "restore_pose" not in names, "-> %s" % names)
check("pose_source == scene", r.get("pose_source") == "scene", "-> %s" % r.get("pose_source"))
check("scene_source == manifest", r.get("scene_source") == "manifest", "-> %s" % r.get("scene_source"))
check("scene == simple", r.get("scene") == "simple", "-> %s" % r.get("scene"))
check("case_id 原样返回", r.get("case_id") == "stop_001", "")

expect_error("reset(未知 case) 默认报错", lambda: T.reset("D4_temp_1126", render=False),
             "找不到")
CALLS.clear()
r2 = T.reset("D4_temp_1126", render=False, allow_restore_pose=True)
names2 = [c[0] for c in CALLS]
check("显式 allow_restore_pose 才退回旧存档",
      r2.get("pose_source") == "restore_pose" and "restore_pose" in names2,
      "-> %s / %s" % (r2.get("pose_source"), names2))

print("\n【A1-4】manifest 缺 scene_config 列时直接报错（不按 scene 名猜）")
print("=" * 78)
mp = os.path.join(HERE, "data", "manifest.csv")
with io.open(mp, encoding="utf-8-sig", newline="") as f:
    rows = list(csv.DictReader(f))
fields = [k for k in rows[0].keys() if k not in ("scene_config", "availability")]
legacy = os.path.join(TMP, "manifest_legacy.csv")
with io.open(legacy, "w", encoding="utf-8", newline="") as f:
    w = csv.DictWriter(f, fieldnames=fields)
    w.writeheader()
    for row in rows:
        w.writerow({k: row.get(k, "") for k in fields})
_orig_manifest = T.MANIFEST_PATH
T.MANIFEST_PATH = legacy
try:
    expect_error("旧 13 列 manifest -> 报缺 scene_config",
                 lambda: T._load_scene("stop_001"), "scene_config")
finally:
    T.MANIFEST_PATH = _orig_manifest

print("\n【A1-5】manifest 缺 availability 列 / 该列为空 -> 拒绝（HK 2026-12-02 复核）")
print("=" * 78)


def _write_manifest(path, drop=(), blank=()):
    """按原清单造变体：drop 里的列删掉，blank 里的列清空。"""
    fields = [k for k in rows[0].keys() if k not in drop]
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if k in blank else row.get(k, "")) for k in fields})
    return path


def _with_manifest(path, fn):
    T.MANIFEST_PATH = path
    try:
        return fn()
    finally:
        T.MANIFEST_PATH = _orig_manifest


p_no_avail = _write_manifest(os.path.join(TMP, "manifest_no_availability.csv"),
                             drop=("availability",))
p_blank_avail = _write_manifest(os.path.join(TMP, "manifest_blank_availability.csv"),
                                blank=("availability",))
p_no_scene = _write_manifest(os.path.join(TMP, "manifest_no_scene.csv"), drop=("scene",))

expect_error("缺 availability 列 -> 报错",
             lambda: _with_manifest(p_no_avail, lambda: T._load_scene("simple_near_001")),
             "availability")
expect_error("availability 为空 -> 报错",
             lambda: _with_manifest(p_blank_avail, lambda: T._load_scene("simple_near_001")),
             "availability")
expect_error("缺 scene 列 -> 报错",
             lambda: _with_manifest(p_no_scene, lambda: T._load_scene("simple_near_001")),
             "scene")
expect_error("reset 同样拒绝空 availability",
             lambda: _with_manifest(p_blank_avail, lambda: T.reset("simple_near_001", render=False)),
             "availability")


def _validate_under_blank():
    return T.validate("simple_near_001", {"name": "pan", "value": 5, "unit": "degree"},
                      current_pose={"location": [7.36, -6.93, 4.96],
                                    "rotation": [1.1, 0.0, 0.9]})


v_blank = _with_manifest(p_blank_avail, _validate_under_blank)
check("validate 返回 ok=False", v_blank.get("ok") is False, "-> %s" % v_blank.get("reason", "")[:40])

print("\n【A1-6】正常清单仍全部可执行（改动未误伤）")
print("=" * 78)
for cid in ("simple_near_001", "simple_far_001", "stop_001",
            "complex_near_001", "complex_far_001"):
    s = _with_manifest(_orig_manifest, lambda c=cid: T._load_scene(c))
    check("%s 可解析" % cid, bool(s.get("start_pose", {}).get("location")), "")

print("\n【A1-7】manifest 重复 case_id -> 拒绝（HK 2026-12-02 复核）")
print("=" * 78)
p_dup = os.path.join(TMP, "manifest_dup_case.csv")
with io.open(p_dup, "w", encoding="utf-8", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader()
    for row in rows:
        w.writerow(row)
    dup = dict(rows[1])                      # 把 simple_near_001 再写一遍
    dup["scene"] = "complex"
    dup["scene_config"] = "../scenes/complex/scene.json"
    w.writerow(dup)
expect_error("重复 case_id -> 报错",
             lambda: _with_manifest(p_dup, lambda: T._load_scene("simple_near_001")),
             "重复")
expect_error("重复时 reset 也拒绝",
             lambda: _with_manifest(p_dup, lambda: T.reset("simple_near_001", render=False)),
             "重复")

print("\n【A1-8】两份 Schema 必须能被真实 JSON 解析（HK 2026-12-02 复核）")
print("=" * 78)
for rel in ("interfaces/tools.json", "interfaces/tools.zh.json"):
    path = os.path.join(HERE, rel)
    try:
        with io.open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (ValueError, OSError) as e:
        check("%s 解析" % rel, False, "-> %s" % e)
        continue
    check("%s 解析" % rel, isinstance(doc, dict) and len(doc) > 0,
          "-> %d 个顶层键" % (len(doc) if isinstance(doc, dict) else -1))
    # 解析后还要能逐条取到文本字段：引号没转义时这里会先挂在上面一步，兜底再查一遍
    texts = [v for v in doc.values() if isinstance(v, str)]
    check("%s 文本字段可读" % rel, all("\x00" not in v for v in texts) and len(texts) > 0,
          "-> %d 段" % len(texts))

print("\n" + "=" * 78)
print("【A2】goal_to_actions explain 四状态")
print("=" * 78)
cases = [
    ("ok        有动作", {"target_center": [0.62, 0.5], "target_height_ratio": 0.35}, "ok"),
    ("satisfied 已在死区", {"target_center": [0.51, 0.49], "target_height_ratio": 0.52}, "satisfied"),
    ("invalid   字段形状错", {"target_center": "abc", "target_height_ratio": 0.3}, "invalid"),
    ("unsupported 缺目标字段", {"subject": "cube"}, "unsupported"),
]
for label, goal, want in cases:
    got = T.goal_to_actions(goal, explain=True)
    check(label, got.get("status") == want,
          "-> status=%s actions=%d reason=%.24s" % (got.get("status"), len(got.get("actions", [])),
                                                    got.get("reason", "")))

print("\n默认 list 模式（不传 explain）行为：")
g = T.goal_to_actions({"subject": "cube"})
check("unsupported 返回 []（不抛错）", g == [], "-> %r" % (g,))
g = T.goal_to_actions({"target_center": [0.51, 0.49], "target_height_ratio": 0.52})
check("satisfied 返回 []", g == [], "-> %r" % (g,))
expect_error("invalid 抛 ToolError", lambda: T.goal_to_actions({"target_center": "abc"}))

print("\n" + "=" * 78)
print("【C1】max_actions 预算校验（预算为 0 不得当作 satisfied）")
print("=" * 78)
bias = {"target_center": [0.9, 0.5], "target_height_ratio": 0.35}
for ma, want in ((0, "invalid"), (-1, "invalid"), ("abc", "invalid"), (1, "ok"), (3, "ok")):
    got = T.goal_to_actions(bias, current_center=[0.5, 0.5], current_height_ratio=0.5,
                            max_actions=ma, explain=True)
    check("max_actions=%-4r -> %s" % (ma, want), got.get("status") == want,
          "-> status=%s actions=%d" % (got.get("status"), len(got.get("actions", []))))
got = T.goal_to_actions(bias, current_center=[0.5, 0.5], current_height_ratio=0.5,
                        max_actions=1, explain=True)
check("max_actions=1 只出 1 个动作", len(got.get("actions", [])) == 1,
      "-> %d 个" % len(got.get("actions", [])))
inzone = {"target_center": [0.51, 0.49], "target_height_ratio": 0.52}
got = T.goal_to_actions(inzone, explain=True, max_actions=0)
check("死区内 + max_actions=0 -> invalid（先校验参数）", got.get("status") == "invalid",
      "-> %s" % got.get("status"))

print("\n" + "=" * 78)
print("【C4 / C7】说明文字已落到源码与 Schema")
print("=" * 78)
doc = T.run_temp_script.__doc__ or ""
check("run_temp_script 标注受信任脚本原型", "受信任脚本原型" in doc, "")
check("run_temp_script 写明 allowed_dir 已生效且非沙箱",
      "allowed_dir" in doc and "不是安全沙箱" in doc, "")
check("run_temp_script 写明默认关闭", "默认关闭" in doc, "")
sdoc = T.step.__doc__ or ""
check("step 写明失败不回滚", "不会回滚" in sdoc, "")

print("\n" + "=" * 78)
print("【A-DEC】A 2026-12-02 的决定（第 1~7 条）与纠正 1")
print("=" * 78)


def st(goal, **kw):
    return T.goal_to_actions(goal, current_center=[0.5, 0.5],
                             current_height_ratio=0.5, explain=True, **kw)


# 第 1 条：构图输入合法 —— 有限实数、0~1、中心恰好两个、拒绝布尔与字符串
bad_inputs = [
    ("NaN 中心", {"target_center": [float("nan"), 0.5], "target_height_ratio": 0.4}),
    ("inf 中心", {"target_center": [float("inf"), 0.5], "target_height_ratio": 0.4}),
    ("越界 1.5", {"target_center": [1.5, 0.5], "target_height_ratio": 0.4}),
    ("负值 -0.2", {"target_center": [-0.2, 0.5], "target_height_ratio": 0.4}),
    ("字符串 '0.62'", {"target_center": ["0.62", "0.5"], "target_height_ratio": 0.4}),
    ("布尔 True/False", {"target_center": [True, False], "target_height_ratio": 0.4}),
    ("中心 3 个元素", {"target_center": [0.6, 0.5, 0.9], "target_height_ratio": 0.4}),
    ("高度是字符串", {"target_center": [0.6, 0.5], "target_height_ratio": "0.4"}),
    ("高度 inf", {"target_center": [0.6, 0.5], "target_height_ratio": float("inf")}),
]
for label, g in bad_inputs:
    r = st(g)
    check("1 拒绝 %s" % label, r["status"] == "invalid", "-> %s" % r["status"])
r = st({"target_center": [0.9, 0.5], "target_height_ratio": 0.4})
check("1 合法 0.9 仍然出动作", r["status"] == "ok", "-> %s" % r["status"])

# 第 2 条 + 纠正 1：max_actions 严格正整数，不用 int() 截断
for label, v in [("1.5", 1.5), ("True", True), ("'2'", "2"),
                 ("inf", float("inf")), ("nan", float("nan")), ("0", 0), ("-3", -3)]:
    r = st({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, max_actions=v)
    check("2 max_actions=%s -> invalid" % label, r["status"] == "invalid", "-> %s" % r["status"])
r = st({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, max_actions=2)
check("2 max_actions=2 正常", r["status"] == "ok" and len(r["actions"]) <= 2,
      "-> %s/%d 个" % (r["status"], len(r["actions"])))
r = st({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, max_actions=2.0)
check("2 max_actions=2.0 -> invalid（HK 只收 int）", r["status"] == "invalid",
      "-> %s" % r["status"])

# 第 1 条：死区加 1e-9 容差。v3.3 起默认容差收紧为 center 0.02 / 大小相对 8%，
# 旧行为（0.05 绝对死区）用显式参数复现，供 G1/G3 对照组使用。
_old_tol = dict(center_tol=0.05, size_tol_abs=0.05, size_tol_rel=0.0)
r = st({"target_center": [0.55, 0.5], "target_height_ratio": 0.5}, **_old_tol)
check("1 偏差 0.05000000000000004 判 satisfied（显式旧容差）", r["status"] == "satisfied",
      "-> %s" % r["status"])
r = st({"target_center": [0.56, 0.5], "target_height_ratio": 0.5}, **_old_tol)
check("1 偏差 0.06 仍要移动（显式旧容差）", r["status"] == "ok", "-> %s" % r["status"])
r = st({"target_center": [0.519, 0.5], "target_height_ratio": 0.5})
check("1 v3.3 默认 center_tol=0.02：偏差 0.019 satisfied", r["status"] == "satisfied",
      "-> %s" % r["status"])
r = st({"target_center": [0.521, 0.5], "target_height_ratio": 0.5})
check("1 v3.3 默认 center_tol=0.02：偏差 0.021 要移动", r["status"] == "ok",
      "-> %s" % r["status"])

# 第 3 条：unit 必填，validate 与 apply_action 口径一致
v = T.validate("simple", {"name": "truck", "value": 1})
check("3 validate 缺 unit 不通过", v["ok"] is False and "unit" in v["reason"],
      "-> %s" % v["reason"][:38])
v = T.validate("simple", {"name": "truck", "value": 1, "unit": "scene_unit"})
check("3 validate 带 unit 通过", v["ok"] is True, "-> %s" % v["reason"])
expect_error("3 apply_action 缺 unit 抛错",
             lambda: T.apply_action({"location": [0, 0, 0], "rotation": [0, 0, 0]},
                                    {"name": "truck", "value": 1}), "unit")
v = T.validate("simple", {"name": "truck", "value": True, "unit": "scene_unit"})
check("3 validate 拒绝布尔 value", v["ok"] is False, "-> %s" % v["reason"][:38])

# 第 3 条：stop 只作外层终止信号
v = T.validate("simple", {"name": "stop"})
check("3 validate 拒绝 stop", v["ok"] is False and "stop" in v["reason"], "")
expect_error("3 step 拒绝 stop", lambda: T.step({"name": "stop"}, "simple"), "stop")
r = T.preview("simple", {"name": "stop"})
check("3 preview 拒绝 stop", r.get("ok") is False, "-> %s" % str(r.get("reason"))[:30])

# 第 4 条：帧名带 run_id，序号从 1，reset 也计数
T.set_run_id("runT")
n1 = T._frame_name("step")
n2 = T._frame_name("step")
n3 = T._frame_name("reset", None, "simple")
check("4 step 序号从 1", n1 == "runT_step_0001.png", "-> %s" % n1)
check("4 step 第二次递增", n2 == "runT_step_0002.png", "-> %s" % n2)
check("4 reset 带 run_id 与 case", n3 == "runT_reset_simple_0001.png", "-> %s" % n3)
T.set_run_id(None)
check("4 未设 run_id 退回旧名", T._frame_name("step") == "step.png", "")

# 第 4 条：已有文件时续号，不覆盖
scan_dir = os.path.join(TMP, "scan")
os.makedirs(scan_dir, exist_ok=True)
io.open(os.path.join(scan_dir, "runS_step_0007.png"), "w").close()
n4 = T._frame_name("step", "runS", output_dir=scan_dir)
check("4 目录已有 0007 -> 续到 0008", n4 == "runS_step_0008.png", "-> %s" % n4)

# 第 4 条：reset / step / preview 实际走 run_id 命名 + filename/output_dir 直传
CALLS.clear()
r = T.reset("simple_near_001", run_id="runR")
check("4 reset 帧名带 run_id 与 case",
      r.get("frame_name") == "runR_reset_simple_near_001_0001.png", "-> %s" % r.get("frame_name"))
check("4 reset 返回服务端实际路径", r.get("frame") == "D:/fake/runR_reset_simple_near_001_0001.png",
      "-> %s" % r.get("frame"))
r = T.reset("simple_near_001", run_id="runR")
check("4 重复 reset 递增不覆盖", r.get("frame_name") == "runR_reset_simple_near_001_0002.png",
      "-> %s" % r.get("frame_name"))

CALLS.clear()
r = T.step({"name": "pan", "value": 5, "unit": "degree"}, "simple",
           run_id="runS2", filename="mine.png", output_dir="D:/fakeout")
args = [c for c in CALLS if c[0] == "render_image"]
check("4 step 透传 filename/output_dir",
      bool(args) and args[-1][1].get("filename") == "mine.png"
      and args[-1][1].get("output_dir") == "D:/fakeout", "-> %s" % (args[-1][1] if args else None))
check("4 step 返回实际路径", r.get("frame") == "D:/fakeout/mine.png", "-> %s" % r.get("frame"))

r = T.preview("simple", {"name": "pan", "value": 5, "unit": "degree"}, run_id="runP")
check("4 preview 帧名带 run_id",
      r.get("frame_name") == "runP_preview_0001.png", "-> %s" % r.get("frame_name"))
expect_error("4 filename 带目录被拒",
             lambda: T.step({"name": "pan", "value": 5, "unit": "degree"}, "simple",
                            filename="../evil.png"))
NO_PATH["on"] = True
expect_error("4 render 未返回 path -> 报错不拼名",
             lambda: T.step({"name": "pan", "value": 5, "unit": "degree"}, "simple",
                            run_id="runN"), "实际图片路径")
NO_PATH["on"] = False

# 第 5 条：case_id / run_id 严格区分，日志带 case_id 与 scene
log_dir = os.path.join(TMP, "logs")
lg = T.RunLogger("runL", base_dir=log_dir, case_id="simple_near_001", scene="simple")
lg.log("round", n=1)
lg.record_committed({"location": [7.3, -6.9, 4.9], "rotation": [1.1, 0.0, 0.8]})
summary = lg.finish()
ev = json.loads(io.open(os.path.join(summary["dir"], "events.jsonl"), encoding="utf-8").readline())
check("5 事件带 run_id", ev.get("run_id") == "runL", "-> %s" % ev.get("run_id"))
check("5 事件带 case_id", ev.get("case_id") == "simple_near_001", "-> %s" % ev.get("case_id"))
check("5 事件带 scene", ev.get("scene") == "simple", "-> %s" % ev.get("scene"))
traj = json.load(io.open(summary["trajectory"], encoding="utf-8"))
check("5 轨迹带 case_id/scene",
      traj.get("case_id") == "simple_near_001" and traj.get("scene") == "simple",
      "-> %s" % ({k: traj.get(k) for k in ("run_id", "case_id", "scene")}))
expect_error("5 run_id 不合法被拒", lambda: T.RunLogger("../evil", base_dir=log_dir))
expect_error("5 case_id 不合法被拒", lambda: T.reset("../evil"))

# 第 5 条：配置缺失不跳过边界/碰撞校验
v = T.validate("default", {"name": "truck", "value": 0.5, "unit": "scene_unit"})
check("5 无场景配置 -> 明确不通过", v["ok"] is False and "场景配置" in v["reason"],
      "-> %s" % v["reason"][:40])
v = T.validate("api_connect_001", {"name": "truck", "value": 0.5, "unit": "scene_unit"})
check("5 占位用例 -> 明确不通过", v["ok"] is False, "-> %s" % v["reason"][:40])
_orig_resolve = T._resolve_scene
T._resolve_scene = lambda cid: ({"max_step": {"scene_unit": 2.0, "degree": 15.0}}, "manifest")
try:
    v = T.validate("x_case", {"name": "truck", "value": 0.5, "unit": "scene_unit"})
    check("5 配置缺 obstacles -> 明确不通过", v["ok"] is False and "obstacles" in v["reason"],
          "-> %s" % v["reason"][:44])
finally:
    T._resolve_scene = _orig_resolve

# 第 6 条：allowed_dir 落实为目录约束；scripted 默认关闭
expect_error("6 scripted 默认关闭", lambda: T.run_temp_script("print(1)"), "暂不启用")
T._SCRIPTED_ENABLED = True
try:
    expect_error("6 allowed_dir 不存在抛错",
                 lambda: T.run_temp_script("print(1)", run_id="t_allow",
                                           allowed_dir=os.path.join(HERE, "__no_such_dir__")),
                 "allowed_dir")
    allow = os.path.join(TMP, "allow")
    os.makedirs(allow, exist_ok=True)
    r = T.run_temp_script("x = 1", run_id="t_ok", allowed_dir=allow,
                          case_id="simple_near_001", scene="simple")
    inside = os.path.realpath(r["dir"]).startswith(os.path.realpath(allow) + os.sep)
    check("6 run 目录落在 allowed_dir 内", inside and r.get("ok") is True,
          "-> %s" % r.get("dir"))
    ev = json.loads(io.open(os.path.join(r["dir"], "events.jsonl"), encoding="utf-8").readline())
    check("6 运行器日志带 case_id/scene",
          ev.get("case_id") == "simple_near_001" and ev.get("scene") == "simple",
          "-> %s/%s" % (ev.get("case_id"), ev.get("scene")))
finally:
    T._SCRIPTED_ENABLED = False

# 第 7 条：数据缺口只作声明（conf 里没有逐图机位，不拿别的场景补）
cfg = json.load(io.open(os.path.join(HERE, "scenes", "simple", "scene.json"), encoding="utf-8"))
check("7 simple 配置无逐图机位字段", "per_image_pose" not in cfg and "poses" not in cfg,
      "-> %s" % sorted(cfg.keys())[:4])
cx = json.load(io.open(os.path.join(HERE, "scenes", "complex", "scene.json"), encoding="utf-8"))
check("7 complex 仅单障碍代理",
      len(cx.get("obstacles", [])) == 1 and cx.get("collision_proxy") is True,
      "-> %d 个障碍" % len(cx.get("obstacles", [])))

print("\n" + "=" * 78)
print("【G】v3.3 分项容差 + 自适应步长（HK 2026-12-03 定稿）")
print("=" * 78)


def g2a(goal, cur=(0.5, 0.5, 0.5), **kw):
    return T.goal_to_actions(goal, current_center=[cur[0], cur[1]],
                             current_height_ratio=cur[2], explain=True, **kw)


# G-a 分项容差：大小用相对目标占比，小主体自动收紧
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.28))
check("G-a 大小差 0.02 < max(0.01,0.08*0.3=0.024) satisfied", r["status"] == "satisfied",
      "-> %s" % r["status"])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.24))
check("G-a 大小差 0.06 > 0.024 要 dolly", r["status"] == "ok"
      and any(a["name"] == "dolly" for a in r["actions"]), "-> %s" % r["status"])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.6}, cur=(0.5, 0.5, 0.53))
check("G-a 大主体容差更宽（0.07 < 0.08*0.6=0.048？否 -> 要动）",
      r["status"] == "ok", "-> %s" % r["status"])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.6}, cur=(0.5, 0.5, 0.55))
check("G-a 大主体 0.05 < 0.048 不成立 -> 0.05>0.048 要动",
      r["status"] == "ok", "-> %s" % r["status"])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.6}, cur=(0.5, 0.5, 0.56))
check("G-a 大主体 0.04 <= 0.048 satisfied", r["status"] == "satisfied", "-> %s" % r["status"])

# G-b 自适应步长：clamp 三段
r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.5})   # dx=0.4 → 45*0.4=18>5
check("G-b pan 饱和段：dx=0.4 -> 5.0（max）", r["actions"][0]["value"] == 5.0,
      "-> %s" % r["actions"][0]["value"])
r = g2a({"target_center": [0.521, 0.5], "target_height_ratio": 0.5})  # dx=0.021 → 0.945
check("G-b pan 下限段：dx=0.021 -> 1.0（min）", r["actions"][0]["value"] == 1.0,
      "-> %s" % r["actions"][0]["value"])
r = g2a({"target_center": [0.53, 0.5], "target_height_ratio": 0.5})   # dx=0.03 → 1.35
check("G-b pan 中间段：dx=0.03 -> 1.35", r["actions"][0]["value"] == 1.35,
      "-> %s" % r["actions"][0]["value"])

# G-c dolly 死拍式（HK 数据回放）
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3535}, cur=(0.5, 0.5, 0.207))
check("G-c E 首态回放：ch=0.207,dh=0.1465 -> 8.788 截为 0.5",
      [a["value"] for a in r["actions"] if a["name"] == "dolly"] == [0.5],
      "-> %s" % [a["value"] for a in r["actions"]])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.5}, cur=(0.5, 0.5, 0.541))
check("G-c 近→远：ch=0.541,dh=-0.041 -> -0.36",
      [a["value"] for a in r["actions"] if a["name"] == "dolly"] == [-0.36],
      "-> %s" % [a["value"] for a in r["actions"]])
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.66}, cur=(0.5, 0.5, 0.6))
check("G-c ch=0.60,dh=0.06 -> 0.429（不饱和不触底；中段仅在 th 较大时存在，"
      "th≈0.35 全程饱和，与 HK 回放一致）",
      [a["value"] for a in r["actions"] if a["name"] == "dolly"] == [0.429],
      "-> %s" % [a["value"] for a in r["actions"]])

# G-d 显式 dolly_max：放大上限走显式参数（默认 0.5 不变）
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3535},
        cur=(0.5, 0.5, 0.207), step_policy={"dolly_max": 2.0})
check("G-d dolly_max=2.0 显式放大：8.788 截为 2.0",
      [a["value"] for a in r["actions"] if a["name"] == "dolly"] == [2.0],
      "-> %s" % [a["value"] for a in r["actions"]])
r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.35})
check("G-d 默认 dolly_max 仍 0.5",
      all(abs(a["value"]) <= 0.5 for a in r["actions"] if a["name"] == "dolly"), "")

# G-e 舍入护栏（HK 2026-12-03 例：上限 0.5006，round 成 0.501 会越界）
r = g2a({"target_center": [0.521, 0.5], "target_height_ratio": 0.5},
        step_policy={"pan_max": 0.5006, "pan_min": 0.1, "k_pan": 45.0})
check("G-e 舍入护栏：0.5006 round→0.501 后回落，不越界",
      r["actions"][0]["value"] == 0.5006 and abs(r["actions"][0]["value"]) <= 0.5006,
      "-> %s" % r["actions"][0]["value"])

# G-f ch=0 边界：需 dolly 且 ch < 0.02 -> 显式 invalid；不需 dolly 不误拦 pan/tilt
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.01))
check("G-f ch=0.01 需 dolly -> invalid", r["status"] == "invalid" and "主体检测" in r["reason"],
      "-> %s/%.30s" % (r["status"], r["reason"]))
r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.02}, cur=(0.5, 0.5, 0.01))
check("G-f ch=0.01 不需 dolly -> pan 正常不误拦",
      r["status"] == "ok" and [a["name"] for a in r["actions"]] == ["pan"],
      "-> %s/%s" % (r["status"], [a["name"] for a in r["actions"]]))
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.02))
check("G-f ch=0.02 恰在 ch_min 上 -> 不 invalid", r["status"] == "ok", "-> %s" % r["status"])

# G-g step_policy 参数校验
for label, kw, frag in [
    ("pan_min>pan_max", {"pan_min": 6.0, "pan_max": 5.0}, "不能大于"),
    ("dolly_s>1", {"dolly_s": 1.5}, "(0, 1]"),
    ("未知键", {"foo": 1}, "未知键"),
    ("bool 值", {"k_pan": True}, "布尔"),
    ("字符串值", {"dolly_c": "0.35"}, "字符串"),
    ("NaN", {"k_tilt": float("nan")}, "有限"),
    ("负 dolly_min", {"dolly_min": -0.1}, "正数"),
    ("mode 非法", {"mode": "turbo"}, "fixed"),
]:
    r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, step_policy=kw)
    check("G-g step_policy %s -> invalid" % label, r["status"] == "invalid",
          "-> %s/%.34s" % (r["status"], r["reason"]))
r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, step_policy="x")
check("G-g step_policy 非对象 -> invalid", r["status"] == "invalid", "-> %s" % r["status"])
for label, kw in [("center_tol=0.6", {"center_tol": 0.6}),
                  ("size_tol_rel=-0.1", {"size_tol_rel": -0.1}),
                  ("size_tol_abs=True", {"size_tol_abs": True}),
                  ("center_tol='0.02'", {"center_tol": "0.02"})]:
    r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.4}, **kw)
    check("G-g 容差 %s -> invalid" % label, r["status"] == "invalid", "-> %s" % r["status"])

# G-h fixed 模式复现 v3.2 步长（G1/G3 对照组口径）
r = g2a({"target_center": [0.62, 0.5], "target_height_ratio": 0.35},
        step_policy={"mode": "fixed"})
check("G-h fixed 模式出 v3.2 步长 pan ±5 / dolly ±0.5",
      [(a["name"], a["value"]) for a in r["actions"]] == [("pan", 5.0), ("dolly", -0.5)],
      "-> %s" % [(a["name"], a["value"]) for a in r["actions"]])
r = g2a({"target_center": [0.62, 0.5], "target_height_ratio": 0.35},
        step_policy={"mode": "fixed"}, **_old_tol)
check("G-h fixed + 旧容差 = 完整 v3.2 行为（G1 基线）",
      [(a["name"], a["value"]) for a in r["actions"]] == [("pan", 5.0), ("dolly", -0.5)],
      "-> %s" % [(a["name"], a["value"]) for a in r["actions"]])

# G-i satisfied 理由带容差数值；CH_MIN 常量存在（Schema/文档锚点）
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.5})
check("G-i satisfied 理由含分项容差数值", "0.020" in r["reason"], "-> %.40s" % r["reason"])
check("G-i CH_MIN=0.02 模块常量", T.CH_MIN == 0.02, "-> %r" % T.CH_MIN)

# G-j 非有限中间结果 -> invalid（HK 2026-12-09 V33-1 定稿约定"非有限中间结果 invalid"）
# 复现 1：dolly_c=5e-324，分母 c·ch² 下溢为 0；修复前 explain=True 也抛 ZeroDivisionError
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.02),
        step_policy={"dolly_c": 5e-324})
check("G-j dolly_c=5e-324 分母下溢 -> invalid（不抛 ZeroDivisionError）",
      r["status"] == "invalid" and "下溢" in r["reason"],
      "-> %s/%.36s" % (r["status"], r["reason"]))
try:
    T.goal_to_actions({"target_center": [0.5, 0.5], "target_height_ratio": 0.3},
                      current_center=[0.5, 0.5], current_height_ratio=0.02,
                      step_policy={"dolly_c": 5e-324})
    _raised = "无异常"
except T.ToolError:
    _raised = "ToolError"
except ZeroDivisionError:
    _raised = "ZeroDivisionError"
check("G-j 非 explain 模式下溢 -> ToolError 而非 ZeroDivisionError",
      _raised == "ToolError", "-> %s" % _raised)
# 复现 2：dolly_c=1e-320，分母落最小非规格化数，0.9*0.28/5e-324 ≈ 5e322 溢出 inf；
# 修复前被 _clamp_round 截成 0.5 返回 ok
r = g2a({"target_center": [0.5, 0.5], "target_height_ratio": 0.3}, cur=(0.5, 0.5, 0.02),
        step_policy={"dolly_c": 1e-320})
check("G-j dolly_c=1e-320 结果溢出 inf -> invalid（不截成 0.5 返回 ok）",
      r["status"] == "invalid" and "非有限" in r["reason"],
      "-> %s/%.36s" % (r["status"], r["reason"]))
# ch_min 允许下调（V33-2 裁定）：低于 0.02 不在参数校验层被拒，风险由调用方承担；
# 下调后小主体 dolly 放行（默认 ch_min=0.02 时同一输入会被 G-f 规则拦下）
r = g2a({"target_center": [0.9, 0.5], "target_height_ratio": 0.02}, cur=(0.5, 0.5, 0.005),
        step_policy={"ch_min": 0.001})
check("G-j ch_min=0.001 允许下调，ch=0.005 小主体 dolly 放行",
      r["status"] == "ok" and [a["name"] for a in r["actions"]] == ["pan", "dolly"],
      "-> %s/%s" % (r["status"], [a["name"] for a in r["actions"]]))

print("\n" + "=" * 78)
print("【原自测】python agent_tools.py validate 的 3 条内置用例")
print("=" * 78)
tests = [
    ("合法", "simple", {"name": "truck", "value": 0.5, "unit": "scene_unit"}),
    ("超步长", "simple", {"name": "pan", "value": 30, "unit": "degree"}),
    ("停止", "simple", {"name": "stop"}),
]
for label, cid, act in tests:
    print("  %-6s -> %s" % (label, T.validate(cid, act)))

shutil.rmtree(TMP, ignore_errors=True)
print("\n" + "=" * 78)
print("结果：PASS %d / FAIL %d" % (ok, bad))
print("=" * 78)
sys.exit(1 if bad else 0)
