bl_info = {
    "name": "Blender Studio MCP Bridge",
    "author": "Abdu Helal",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > Studio MCP",
    "description": "Live TCP JSON bridge allowing MCP AI clients (Claude Code, Claude Desktop, Cursor) to inspect, model, shade, animate, and render inside Blender.",
    "category": "Interface",
}

import json
import os
import queue
import socket
import sys
import threading
import bpy

MCP_HOST = "127.0.0.1"
MCP_PORT = int(os.environ.get("BLENDER_MCP_PORT", "9876"))
OPS_DIR = os.environ.get("BLENDER_MCP_OPS_DIR") or os.path.dirname(os.path.abspath(__file__))

if OPS_DIR not in sys.path:
    sys.path.insert(0, OPS_DIR)

_server_socket = None
_server_thread = None
_running = False
_cmd_queue = queue.Queue()


def _load_dispatch():
    import importlib
    import blender_ops
    importlib.reload(blender_ops)
    return blender_ops.dispatch_operation


def _handle_client(conn):
    try:
        conn.settimeout(300.0)
        chunks = []
        while True:
            data = conn.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            return
        req = json.loads(raw)
        done_evt = threading.Event()
        holder = {}
        _cmd_queue.put((req, holder, done_evt))
        done_evt.wait(timeout=300.0)
        resp = holder.get("response", {"ok": False, "error": "Blender main-thread execution timeout."})
        payload = (json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8")
        conn.sendall(payload)
    except Exception as ex:
        try:
            err = (json.dumps({"ok": False, "error": str(ex)}) + "\n").encode("utf-8")
            conn.sendall(err)
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _accept_loop():
    global _running
    while _running and _server_socket:
        try:
            conn, _addr = _server_socket.accept()
            threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()
        except socket.timeout:
            continue
        except OSError:
            break


def _main_thread_timer():
    while not _cmd_queue.empty():
        req, holder, done_evt = _cmd_queue.get()
        try:
            dispatch = _load_dispatch()
            holder["response"] = dispatch(req.get("op"), req.get("args", {}))
        except Exception as ex:
            holder["response"] = {"ok": False, "error": str(ex)}
        finally:
            done_evt.set()
    return 0.05 if _running else None


def start_mcp_server():
    global _server_socket, _server_thread, _running
    if bpy.app.background or _running:
        return False
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.5)
        sock.bind((MCP_HOST, MCP_PORT))
        sock.listen(8)
        _server_socket = sock
        _running = True
        _server_thread = threading.Thread(target=_accept_loop, daemon=True)
        _server_thread.start()
        if not bpy.app.timers.is_registered(_main_thread_timer):
            bpy.app.timers.register(_main_thread_timer, first_interval=0.05, persistent=True)
        print(f"[Antigravity MCP] Live bridge listening on {MCP_HOST}:{MCP_PORT}")
        return True
    except OSError as ex:
        print(f"[Antigravity MCP] Could not bind {MCP_HOST}:{MCP_PORT}: {ex}")
        _running = False
        return False


def stop_mcp_server():
    global _server_socket, _running
    _running = False
    if _server_socket:
        try:
            _server_socket.close()
        except Exception:
            pass
        _server_socket = None
    print("[Antigravity MCP] Live bridge stopped.")


class ANTIGRAVITY_OT_StartMCP(bpy.types.Operator):
    bl_idname = "antigravity.start_mcp"
    bl_label = "Start Antigravity MCP"
    def execute(self, context):
        ok = start_mcp_server()
        self.report({"INFO" if ok else "WARNING"}, "MCP listening on 127.0.0.1:9876" if ok else "Port 9876 already in use")
        return {"FINISHED"}


class ANTIGRAVITY_OT_StopMCP(bpy.types.Operator):
    bl_idname = "antigravity.stop_mcp"
    bl_label = "Stop Antigravity MCP"
    def execute(self, context):
        stop_mcp_server()
        self.report({"INFO"}, "Antigravity MCP stopped")
        return {"FINISHED"}


class ANTIGRAVITY_PT_MCPPanel(bpy.types.Panel):
    bl_label = "Antigravity MCP"
    bl_idname = "ANTIGRAVITY_PT_MCPPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Antigravity MCP"

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        if _running:
            box.label(text="Status: LIVE (127.0.0.1:9876)", icon="CHECKMARK")
            layout.operator("antigravity.stop_mcp", icon="PAUSE")
        else:
            box.label(text="Status: Stopped", icon="X")
            layout.operator("antigravity.start_mcp", icon="PLAY")


CLASSES = (ANTIGRAVITY_OT_StartMCP, ANTIGRAVITY_OT_StopMCP, ANTIGRAVITY_PT_MCPPanel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if not bpy.app.background:
        bpy.app.timers.register(lambda: (start_mcp_server(), None)[1], first_interval=0.5, persistent=True)


def unregister():
    stop_mcp_server()
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
