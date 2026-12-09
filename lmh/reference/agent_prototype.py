import json
import os
import subprocess
import time
from openai import OpenAI
from mcp.client.session import ClientSession
from mcp.client.stdio import stdio_client

API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")  # Historical reference only; never store credentials.
BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = "qwen4-max"
STATE_PATH = "agent_state.json"
TEMP_DIR = "./tmp_script"
os.makedirs(TEMP_DIR, exist_ok=True)

client = OpenAI(api_key=API_KEY, base_url=BASE_URL)

# 加载保存状态
def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "task": "清空Blender场景，创建立方体，移动相机，渲染图片",
        "history": [],
        "done": False
    }

def save_state(state):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

# 临时脚本执行
def run_temp_script(code: str):
    fn = os.path.join(TEMP_DIR, f"run_{int(time.time())}.py")
    with open(fn, "w", encoding="utf-8") as f:
        f.write(code)
    try:
        ret = subprocess.run(
            ["python", fn],
            capture_output=True, text=True, timeout=30
        )
        return {"stdout": ret.stdout, "stderr": ret.stderr, "code": ret.returncode}
    except Exception as e:
        return {"error": str(e)}

# 工具定义，给LLM
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "blender_tcp_call",
            "description": "调用blender-tcp MCP工具，可用工具：create_cube,create_object,clear_all_objects,move_camera,get_camera_pose,render_image,set_camera_pose,save_pose,restore_pose,list_poses",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type":"string","description":"上面10个里面选一个，去掉前缀blender-tcp_"},
                    "args": {"type":"object","description":"该工具对应的参数"}
                },
                "required": ["tool_name","args"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_python_code",
            "description": "运行一段临时Python代码，用于计算、文件处理",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type":"string"}},
                "required": ["code"]
            }
        }
    }
]

async def agent_loop():
    state = load_state()
    print(f"Agent启动 | 目标：{state['task']}")
    # 这里注意：如果你是WorkBuddy托管MCP，两种模式：
    # 方案A：Agent作为独立MCP客户端，连接WorkBuddy的MCP服务（推荐，你现在的场景）
    # 方案B：Agent自己封装成MCP给WorkBuddy调用
    # 下面先写【Agent主动调用 blender-tcp MCP】的逻辑框架
    # 如果你是 WorkBuddy 已经加载好 blender-tcp，Agent就不需要再启动stdio，直接交给WorkBuddy调度
    # 👉 如果你想要【Agent跑在本地，由WorkBuddy调用Agent】，我可以改成Agent作为MCP Server

    messages = [
        {"role":"system", "content":"你是本地执行Agent，循环完成任务。可以调用blender_tcp_call控制Blender，或者run_python_code运行脚本。每一步拿到执行结果继续规划，直到任务完成。完成后输出任务总结。"}
    ]
    messages.append({"role":"user", "content":f"任务目标：{state['task']}"})

    while not state["done"]:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.2
        )
        msg = resp.choices[0].message
        messages.append(msg)

        if not msg.tool_calls:
            # 无工具调用 = 任务结束
            print("✅ 模型判定任务结束：", msg.content)
            state["done"] = True
            state["history"].append({"type":"finish", "content":msg.content})
            save_state(state)
            break

        for tool_call in msg.tool_calls:
            fname = tool_call.function.name
            arg = json.loads(tool_call.function.arguments)
            print(f"\n🔧 调用工具：{fname} | 参数：{arg}")

            if fname == "run_python_code":
                res = run_temp_script(arg["code"])
            elif fname == "blender_tcp_call":
                # 这里是关键：如果是WorkBuddy里的blender-tcp，工具调用由WorkBuddy负责转发
                # 如果你是独立Agent直连MCP，这里才需要mcp client session调用
                res = {"hint":"该blender-tcp工具由WorkBuddy MCP层执行，Agent只负责生成调用参数"}
            else:
                res = {"error":"unknown tool"}

            print(f"📤 工具返回：{res}")
            messages.append({
                "role":"tool",
                "tool_call_id": tool_call.id,
                "content": json.dumps(res, ensure_ascii=False)
            })
            state["history"].append({
                "tool": fname,
                "input": arg,
                "output": res
            })
        save_state(state)
        await asyncio.sleep(0.3)

if __name__ == "__main__":
    import asyncio
    asyncio.run(agent_loop())
