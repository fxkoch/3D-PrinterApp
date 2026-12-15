"""A small Moonraker stand-in for the parts the U1 simulator does not offer: streamed file upload with print start,
file list, print start/pause/resume/cancel, G-code scripts, gcode_store and the U1 camera (monitor.jpg only appears
while camera.start_monitor arrives over the WebSocket, like on the real printer). Runs inside the test's event loop."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from aiohttp import web

JPEG = (Path(__file__).resolve().parents[2] / "tools" / "virtualprinters" / "camera_test.jpg").read_bytes()


class FakeMoonraker:
    def __init__(self, upload_dir: Path) -> None:
        self.upload_dir = upload_dir
        self.state = "standby"
        self.filename = ""
        self.progress = 0.0
        self.scripts: list[str] = []
        self.calls: list[str] = []
        self.uploads: dict[str, dict] = {}
        self.woken_at = 0.0
        self.wake_calls = 0
        self.console: list[dict] = []
        self.history: list[dict] = []        # /server/history/list jobs (newest first)
        self.tool_targets = [0.0, 0.0]
        self.bed_target = 0.0
        self.runner: web.AppRunner | None = None
        self.port = 0

    def app(self) -> web.Application:
        app = web.Application(client_max_size=1024 * 1024)
        r = app.router
        r.add_get("/printer/objects/query", self.query)
        r.add_get("/printer/info", self.info)
        r.add_post("/printer/gcode/script", self.script)
        r.add_post("/printer/print/start", self.start)
        r.add_post("/printer/print/{action}", self.control)
        r.add_get("/server/files/list", self.files)
        r.add_post("/server/files/upload", self.upload)
        r.add_get("/server/gcode_store", self.gcode_store)
        r.add_get("/server/webcams/list", self.webcams)
        r.add_get("/server/files/camera/monitor.jpg", self.monitor)
        r.add_get("/server/files/gcodes/{name:.+}", self.download)
        r.add_get("/server/files/metadata", self.metadata)
        r.add_get("/server/history/list", self.history_list)
        r.add_get("/websocket", self.websocket)
        return app

    async def metadata(self, request: web.Request) -> web.Response:
        info = self.uploads.get(request.query.get("filename", ""))
        if info is None:
            return web.json_response({"error": {"code": 404, "message": "Metadata not available"}}, status=404)
        return web.json_response({"result": {"filename": info["name"], "size": info["size"],
                                             "modified": info["modified"], **info.get("meta", {})}})

    async def history_list(self, request: web.Request) -> web.Response:
        return web.json_response({"result": {"count": len(self.history), "jobs": self.history}})

    async def download(self, request: web.Request) -> web.StreamResponse:
        """Read-only G-code download (the 3D preview fetches the running file this way)."""
        info = self.uploads.get(request.match_info["name"])
        if info is None:
            return web.json_response({"error": {"code": 404, "message": "Not found"}}, status=404)
        self.calls.append(f"download:{info['name']}")
        return web.FileResponse(info["path"])

    async def serve(self) -> int:
        self.runner = web.AppRunner(self.app())
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self.runner:
            await self.runner.cleanup()

    # --- handlers --------------------------------------------------------------------------------------------------
    async def info(self, request: web.Request) -> web.Response:
        return web.json_response({"result": {"software_version": "1.2.0-fake"}})

    async def gcode_store(self, request: web.Request) -> web.Response:
        return web.json_response({"result": {"gcode_store": self.console}})

    async def webcams(self, request: web.Request) -> web.Response:
        return web.json_response({"result": {"webcams": []}})
    async def query(self, request: web.Request) -> web.Response:
        self.calls.append("query")
        status = {
            "print_stats": {"state": self.state, "filename": self.filename, "message": "", "print_duration": 600.0,
                            "total_duration": 750.0,
                            "info": {"current_layer": 12 if self.state != "standby" else None, "total_layer": 200}},
            "display_status": {"progress": self.progress}, "virtual_sdcard": {"progress": self.progress},
            "heater_bed": {"temperature": 59.8, "target": self.bed_target},
            "extruder": {"temperature": 214.6, "target": self.tool_targets[0]},
            "extruder1": {"temperature": 24.0, "target": self.tool_targets[1]},
            "toolhead": {"extruder": "extruder"}, "gcode_move": {"speed_factor": 1.0},
            "purifier": {"power_detected": True, "mode": 3, "exhaust_fan": {"speed": 0.0}, "inner_fan": {"speed": 0.6},
                         "inner_fan_work_time": 404640},
            "led cavity_led": {"color_data": [[0.0, 0.0, 0.0, 1.0]]},
        }
        return web.json_response({"result": {"eventtime": time.time(), "status": status}})

    async def script(self, request: web.Request) -> web.Response:
        s = request.query.get("script", "")
        self.scripts.append(s)
        for word in s.split():
            if s.startswith("M140") and word.startswith("S"):
                self.bed_target = float(word[1:])
        if s.startswith("M104"):
            parts = dict((w[0], w[1:]) for w in s.split()[1:])
            self.tool_targets[int(parts.get("T", "0"))] = float(parts["S"])
        return web.json_response({"result": "ok"})

    async def start(self, request: web.Request) -> web.Response:
        name = request.query.get("filename", "")
        if name not in self.uploads:
            return web.json_response({"error": {"code": 404, "message": f"File {name} does not exist"}}, status=404)
        self.state, self.filename = "printing", name
        self.calls.append(f"start:{name}")
        return web.json_response({"result": "ok"})

    async def control(self, request: web.Request) -> web.Response:
        action = request.match_info["action"]
        self.calls.append(action)
        self.state = {"pause": "paused", "resume": "printing", "cancel": "cancelled"}.get(action, self.state)
        return web.json_response({"result": "ok"})

    async def files(self, request: web.Request) -> web.Response:
        items = [{"path": n, "modified": u["modified"], "size": u["size"], "permissions": "rw"}
                 for n, u in self.uploads.items()]
        return web.json_response({"result": items})

    async def upload(self, request: web.Request) -> web.Response:
        reader = await request.multipart()
        fields: dict[str, str] = {}
        info = None
        while (part := await reader.next()) is not None:
            if part.name == "file":
                target = self.upload_dir / part.filename
                h = hashlib.md5()
                size = 0
                with open(target, "wb") as f:
                    while chunk := await part.read_chunk(65536):
                        h.update(chunk)
                        size += len(chunk)
                        f.write(chunk)
                info = {"name": part.filename, "size": size, "md5": h.hexdigest(), "modified": time.time(),
                        "path": str(target)}
            else:
                fields[part.name] = (await part.read()).decode()
        if info is None:
            return web.json_response({"error": {"code": 400, "message": "No file"}}, status=400)
        info["fields"] = fields
        self.uploads[info["name"]] = info
        started = fields.get("print") == "true" and self.state not in ("printing", "paused")
        if started:
            self.state, self.filename = "printing", info["name"]
        return web.json_response({"item": {"path": info["name"], "root": fields.get("root")}, "print_started": started,
                                  "print_queued": False, "action": "create_file"}, status=201)

    async def monitor(self, request: web.Request) -> web.Response:
        if time.time() - self.woken_at > 10:
            return web.Response(status=404)
        return web.Response(body=JPEG, content_type="image/jpeg")

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            try:
                o = json.loads(msg.data)
            except ValueError:
                continue
            if o.get("method") == "camera.start_monitor" and o.get("params") == {"domain": "lan", "interval": 0}:
                self.woken_at = time.time()
                self.wake_calls += 1
                await ws.send_str(json.dumps({"jsonrpc": "2.0", "id": o.get("id"), "result": {"state": "success"}}))
        return ws
