"""浏览器预览：python -m winclean.gui.devserver --sim 目录 [--port 8765]
用模拟 Windows 跑界面，POST /api/<方法> 调用 Api。只监听 127.0.0.1。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


WEB = os.path.join(os.path.dirname(__file__), "web")


def make_handler(api):
    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=WEB, **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] == "/lang.js":           # 当前语种的文字（FUCHEN_LANG=en 可以看英文版）
                from ..i18n import js
                body = js().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def do_POST(self):
            name = self.path.split("/api/", 1)[-1]
            n = int(self.headers.get("Content-Length") or 0)
            args = json.loads(self.rfile.read(n) or b"[]")
            try:
                if name.startswith("_") or not callable(getattr(api, name, None)):
                    raise AttributeError(name)
                out = getattr(api, name)(*args)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                out = {"__error": str(e)}
            body = json.dumps(out, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim", required=True)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data")
    ap.add_argument("--slow", type=float, default=0, help="每次后端调用多等几毫秒，用来看进度条（演示用）")
    a = ap.parse_args()
    data = a.data or os.path.join(a.sim, "拂尘数据")
    # 界面语言要在读入各模块之前定下来：先告诉它设置文件在哪
    os.environ["FUCHEN_DATA_DIR"] = os.path.abspath(data)
    from ..backend.sim import SimBackend
    from .api import Api
    be = real = SimBackend(a.sim)
    if a.slow:
        import time

        class Slow:
            def __getattr__(self, name):
                v = getattr(real, name)
                if not callable(v):
                    return v

                def call(*x, **k):
                    time.sleep(a.slow / 1000)
                    return v(*x, **k)
                return call
        be = Slow()
    api = Api(be, data)

    def reexec():                       # “设置”里换了语言：预览服务器重启自己，页面随后自动刷新
        srv.server_close()
        os.execv(sys.executable, [sys.executable, "-m", "winclean.gui.devserver"] + sys.argv[1:])
    api.on_restart = reexec
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(api))
    print(f"预览地址 http://127.0.0.1:{a.port}/")
    srv.serve_forever()


if __name__ == "__main__":
    main()
