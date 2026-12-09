# -*- coding: utf-8 -*-
"""
Blender MCP TCP 服务 v2
在原 5 工具基础上补齐：设/读旋转、位姿存档与恢复、渲染可指定文件名。
原工具签名和返回字段保持兼容（get_camera_pose 仍返回 pose 字段 = 位置）。

跑法：在 Blender 的 Python 控制台或后台执行本文件：
    blender --background --python blender_mcp_tcp_v2.py
"""
import json
import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from collections import deque
import bpy
import os

PORT = 13854
clients = []

# 内存位姿存档：Blender 关掉就没了。够首周做图对用（save -> 出图 -> restore）。
pose_store = {}

tools = [
    {
        "name": "create_cube",
        "description": "新建一个立方体",
        "inputSchema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "create_object",
        "description": "在指定位置创建物体（cube/sphere/cylinder/camera/light），可设名字和缩放。用于搭建简单场景",
        "inputSchema": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "description": "cube / sphere / cylinder / camera / light"},
                "name": {"type": "string", "description": "物体名字，如 Subject_Cup"},
                "x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"},
                "sx": {"type": "number", "description": "x 缩放，默认 1"},
                "sy": {"type": "number", "description": "y 缩放，默认 1"},
                "sz": {"type": "number", "description": "z 缩放，默认 1"}
            },
            "required": ["type", "name", "x", "y", "z"]
        }
    },
    {
        "name": "clear_all_objects",
        "description": "清空场景里所有物体",
        "inputSchema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "move_camera",
        "description": "移动相机到指定坐标（只改位置，不改旋转；兼容旧调用）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "z": {"type": "number"}
            },
            "required": ["x", "y", "z"]
        }
    },
    {
        "name": "get_camera_pose",
        "description": "获取相机当前位置和旋转（pose/location 为位置，rotation 为旋转弧度）",
        "inputSchema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "render_image",
        "description": "渲染图片到指定目录，可指定文件名和输出目录",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "输出文件名，默认 render.png"},
                "output_dir": {"type": "string", "description": "输出目录，默认 D:\\Virtual_flat\\lmh\\mcp_blender\\output（本脚本所在机器上）"}
            },
            "required": []
        }
    },
    {
        "name": "set_camera_pose",
        "description": "设置相机完整位姿（位置+旋转），旋转单位为弧度",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "z": {"type": "number"},
                "rx": {"type": "number"},
                "ry": {"type": "number"},
                "rz": {"type": "number"}
            },
            "required": ["x", "y", "z", "rx", "ry", "rz"]
        }
    },
    {
        "name": "save_pose",
        "description": "把当前相机位姿（位置+旋转）存为指定名字",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "存档名，如 simple_near_001_start"}
            },
            "required": ["name"]
        }
    },
    {
        "name": "restore_pose",
        "description": "把相机恢复到已保存的位姿（用于 reset / preview 后恢复基准）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "存档名"}
            },
            "required": ["name"]
        }
    },
    {
        "name": "list_poses",
        "description": "列出当前所有已保存的位姿名字",
        "inputSchema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "get_scene_info",
        "description": "诊断用：返回场景所有物体、相机位姿、灯光能量、渲染引擎和分辨率",
        "inputSchema": {"type": "object", "properties": {}, "required": []}
    }
]


def broadcast(data):
    msg = f"data: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
    for q in clients:
        q.append(msg)


def get_cam():
    # 优先用场景当前激活的相机，避免多个相机时改错对象
    cam = bpy.context.scene.camera
    if cam:
        return cam
    return bpy.data.objects.get("Camera")


def call_tool(tname, targs):
    """执行一个工具，返回 res 字典。"""
    cam = get_cam()

    if tname == "clear_all_objects":
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete()
        return {"ok": True, "msg": "已清空场景"}

    if tname == "create_cube":
        bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 0))
        return {"ok": True, "msg": "创建cube成功"}

    if tname == "create_object":
        obj_type = targs.get("type", "cube")
        name = targs["name"]
        x, y, z = targs["x"], targs["y"], targs["z"]
        sx, sy, sz = targs.get("sx", 1), targs.get("sy", 1), targs.get("sz", 1)
        before = set(bpy.data.objects[:])
        if obj_type == "cube":
            bpy.ops.mesh.primitive_cube_add(size=2, location=(x, y, z))
        elif obj_type == "sphere":
            bpy.ops.mesh.primitive_uv_sphere_add(radius=1, location=(x, y, z))
        elif obj_type == "cylinder":
            bpy.ops.mesh.primitive_cylinder_add(radius=1, depth=2, location=(x, y, z))
        elif obj_type == "camera":
            bpy.ops.object.camera_add(location=(x, y, z))
        elif obj_type == "light":
            bpy.ops.object.light_add(type='POINT', location=(x, y, z))
        else:
            return {"ok": False, "msg": f"未知物体类型 {obj_type}"}
        # 不用 context.active_object（后台线程没有该属性），从集合差集取新物体
        created = [o for o in bpy.data.objects if o not in before]
        obj = created[0] if created else bpy.data.objects.get(name)
        if not obj:
            return {"ok": False, "msg": "创建后未找到新物体"}
        obj.name = name
        if obj_type not in ("camera", "light"):
            obj.scale = (sx, sy, sz)
        if obj_type == "camera":
            bpy.context.scene.camera = obj
        if obj_type == "light":
            obj.data.energy = targs.get("energy", 1200)
        return {"ok": True, "msg": f"创建 {name} 于 ({x},{y},{z})"}

    if tname == "move_camera":
        if not cam:
            return {"ok": False, "msg": "找不到相机"}
        x, y, z = targs["x"], targs["y"], targs["z"]
        cam.location = (x, y, z)
        return {"ok": True, "msg": f"相机移到 {x},{y},{z}"}

    if tname == "set_camera_pose":
        if not cam:
            return {"ok": False, "msg": "找不到相机"}
        x, y, z = targs["x"], targs["y"], targs["z"]
        rx, ry, rz = targs["rx"], targs["ry"], targs["rz"]
        cam.location = (x, y, z)
        cam.rotation_euler = (rx, ry, rz)
        return {"ok": True, "msg": "相机位姿已设置（位置+旋转，弧度）"}

    if tname == "get_camera_pose":
        if not cam:
            return {"ok": False, "msg": "找不到相机"}
        location = list(cam.location)
        rotation = list(cam.rotation_euler)
        return {
            "ok": True,
            "pose": location,        # 兼容旧字段：pose = 位置
            "location": location,
            "rotation": rotation
        }

    if tname == "save_pose":
        if not cam:
            return {"ok": False, "msg": "找不到相机"}
        name = targs["name"]
        pose_store[name] = {
            "location": list(cam.location),
            "rotation": list(cam.rotation_euler)
        }
        return {"ok": True, "msg": f"已保存位姿 {name}", "name": name}

    if tname == "restore_pose":
        name = targs["name"]
        p = pose_store.get(name)
        if not p:
            return {"ok": False, "msg": f"未找到位姿 {name}"}
        if not cam:
            return {"ok": False, "msg": "找不到相机"}
        cam.location = p["location"]
        cam.rotation_euler = p["rotation"]
        return {"ok": True, "msg": f"已恢复位姿 {name}"}

    if tname == "list_poses":
        return {"ok": True, "poses": list(pose_store.keys())}

    if tname == "get_scene_info":
        scene = bpy.context.scene
        active_cam = scene.camera
        objects = []
        for o in bpy.data.objects:
            info = {
                "name": o.name,
                "type": o.type,
                "location": [round(v, 3) for v in o.location],
                "scale": [round(v, 3) for v in o.scale]
            }
            if o.type == "LIGHT":
                info["energy"] = round(o.data.energy, 1)
            objects.append(info)
        return {
            "ok": True,
            "render_engine": scene.render.engine,
            "resolution": [scene.render.resolution_x, scene.render.resolution_y],
            "active_camera": active_cam.name if active_cam else None,
            "active_camera_pose": {
                "location": [round(v, 3) for v in get_cam().location],
                "rotation": [round(v, 3) for v in get_cam().rotation_euler]
            } if get_cam() else None,
            "objects": objects
        }

    if tname == "render_image":
        out_dir = targs.get("output_dir", r"D:\Virtual_flat\lmh\mcp_blender\output")
        os.makedirs(out_dir, exist_ok=True)
        filename = targs.get("filename", "render.png")
        out_path = os.path.join(out_dir, filename)
        bpy.context.scene.render.filepath = out_path
        bpy.ops.render.render(write_still=True)
        return {"ok": True, "path": out_path}

    return {"ok": False, "msg": f"未知工具 {tname}"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/mcp":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = deque()
            clients.append(q)
            try:
                while True:
                    if q:
                        self.wfile.write(q.popleft())
                        self.wfile.flush()
                    else:
                        time.sleep(0.05)
            except Exception:
                pass
            finally:
                if q in clients:
                    clients.remove(q)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/mcp":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        req = json.loads(body.decode("utf-8"))
        method = req.get("method")
        rid = req.get("id")
        params = req.get("params", {})

        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": "0.1.0",
                    "capabilities": {},
                    "serverInfo": {"name": "blender-mcp", "version": "2.0"}
                }
            }
            broadcast({"type": "ready", "tools": tools})
        elif method == "tools/list":
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}
        elif method == "tools/call":
            tname = params["name"]
            targs = params.get("arguments", {})
            try:
                res = call_tool(tname, targs)
            except Exception as e:
                res = {"ok": False, "msg": f"工具执行异常: {e}"}
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]}
            }
        else:
            resp = {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": "unknown method"}}

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(resp, ensure_ascii=False).encode("utf-8"))

    def log_message(self, format, *args):
        return


def server_thread():
    srv = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"✅ MCP服务监听 0.0.0.0:{PORT}（v2，共 {len(tools)} 个工具）")
    srv.serve_forever()


if __name__ == "__main__":
    t = threading.Thread(target=server_thread, daemon=True)
    t.start()
    while True:
        time.sleep(1)
