#!/usr/bin/env python3
"""用 CDP 驱动无头 Chrome，把控制台真实界面截成图（宣传素材用）。

用法：python3 tools/shoot_console.py --url http://127.0.0.1:8088 --out /tmp/shots
不依赖 selenium：只用 websocket-client 说 CDP。
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

import websocket

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class Tab:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=120)
        self.i = 0

    def call(self, method, **params):
        self.i += 1
        self.ws.send(json.dumps({"id": self.i, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.i:
                if "error" in msg:
                    raise RuntimeError("%s: %s" % (method, msg["error"]))
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=await_promise,
                      returnByValue=True)
        return r.get("result", {}).get("value")

    def shot(self, path):
        r = self.call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        return path


def wait_port(port, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % port, timeout=2) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(0.4)
    raise RuntimeError("Chrome 调试端口没起来")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8088")
    ap.add_argument("--out", default="/tmp/shots")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=1180)
    args = ap.parse_args()

    if not args.port:
        import socket as _s
        with _s.socket() as _x:
            _x.bind(("127.0.0.1", 0))
            args.port = _x.getsockname()[1]   # 端口让系统挑，避免撞上残留实例

    os.makedirs(args.out, exist_ok=True)
    profile = "/tmp/cdp-profile"
    shutil.rmtree(profile, ignore_errors=True)
    proc = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--remote-debugging-port=%d" % args.port,
        "--user-data-dir=" + profile,
        "--window-size=%d,%d" % (args.width, args.height),
        "--force-device-scale-factor=2",
        "--no-first-run", "--no-default-browser-check",
        "about:blank",
    ], stdout=open("/tmp/chrome-cdp.log", "ab"), stderr=subprocess.STDOUT)
    try:
        wait_port(args.port)
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % args.port) as r:
            targets = [x for x in json.loads(r.read()) if x.get("type") == "page"]
        if not targets:
            raise RuntimeError("没有可用的 page target")
        tabinfo = targets[0]
        t = Tab(tabinfo["webSocketDebuggerUrl"])
        t.call("Page.enable")
        t.call("Runtime.enable")
        t.call("Emulation.setDeviceMetricsOverride", width=args.width, height=args.height,
               deviceScaleFactor=2, mobile=False)

        t.call("Page.navigate", url=args.url)
        time.sleep(4)
        # 选设备：所有下拉框统一指向这台 Switch（相册/素材面板的下拉是延迟填充的，缺就补一条）
        picked = t.eval("""(() => {
            const ip = '10.0.99.229', label = 'PC 房 Switch';
            document.querySelectorAll('select').forEach(s => {
                if (![...s.options].some(o => o.value === ip)) {
                    const o = document.createElement('option'); o.value = ip; o.textContent = label;
                    s.appendChild(o);
                }
                s.value = ip;
            });
            const a = document.querySelector('#appDev');
            return a ? a.value : '';
        })()""")
        print("device:", picked)
        # 已安装应用 + 驾驶舱
        t.eval("loadApps(true)")
        time.sleep(16)
        t.eval("refreshLaunch(true)")
        time.sleep(6)
        t.eval("document.querySelector('#launchInfo').scrollIntoView({block:'start'}); window.scrollBy(0,-100)")
        time.sleep(1)
        t.shot(os.path.join(args.out, "01-apps.png"))

        # 相册素材
        t.eval("albLoad(true)")
        time.sleep(12)
        t.eval("document.querySelector('#albDir') && (document.querySelector('#albDir').selectedIndex = 0)")
        t.eval("typeof albFiles === 'function' && albFiles()")
        time.sleep(10)
        t.eval("document.querySelector('#albInfo').scrollIntoView({block:'start'}); window.scrollBy(0,-100)")
        time.sleep(1)
        t.shot(os.path.join(args.out, "02-album.png"))

        # 素材库
        t.eval("assets(true)")
        time.sleep(10)
        t.eval("document.querySelector('#assetInfo').scrollIntoView({block:'start'}); window.scrollBy(0,-100)")
        time.sleep(1)
        t.shot(os.path.join(args.out, "03-assets.png"))

        # 顶部
        t.eval("window.scrollTo(0,0)")
        time.sleep(1)
        t.shot(os.path.join(args.out, "00-top.png"))
        print("done ->", args.out)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
