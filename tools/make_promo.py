#!/usr/bin/env python3
"""TorrentSeedBox 新版本特性推广片 —— 全代码生成（HTML 卡片 → Chrome 截图 → ffmpeg 合成）。

没有任何文生视频模型参与：所有画面由 HTML/CSS 排版 + 真实控制台截图 + 真实相册素材拼出来。

用法：
  python3 tools/make_promo.py --shots /tmp/shots --out ~/Movies/tseed-assets/_out/promo --vertical
"""
import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

import websocket

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1080, 1920

BASE_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: #05070b; }
.card {
  position: relative; width: 1080px; height: 1920px; overflow: hidden;
  background:
    radial-gradient(1200px 700px at 80% -10%, rgba(76,141,255,.28), transparent 60%),
    radial-gradient(900px 600px at -10% 100%, rgba(110,231,255,.16), transparent 60%),
    linear-gradient(180deg, #070b12 0%, #05070b 100%);
  color: #e8eefc;
  font-family: "PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif;
  padding: 120px 84px;
  display: flex; flex-direction: column; justify-content: center;
}
.grid { position: absolute; inset: 0;
  background-image: linear-gradient(rgba(255,255,255,.045) 1px, transparent 1px),
                    linear-gradient(90deg, rgba(255,255,255,.045) 1px, transparent 1px);
  background-size: 60px 60px; mask-image: radial-gradient(circle at 50% 40%, #000 55%, transparent 85%); }
.kicker { font-size: 34px; letter-spacing: .28em; color: #6ee7ff; font-weight: 600; margin-bottom: 34px; }
h1 { font-size: 96px; line-height: 1.12; font-weight: 800; letter-spacing: -.02em; }
h1 .hl { background: linear-gradient(92deg, #6ee7ff, #4c8dff 55%, #a78bfa);
         -webkit-background-clip: text; background-clip: text; color: transparent; }
h2 { font-size: 76px; line-height: 1.18; font-weight: 800; }
p.sub { font-size: 40px; line-height: 1.55; color: #9fb0cc; margin-top: 34px; }
.badge { display: inline-block; padding: 12px 26px; border-radius: 999px; font-size: 30px;
         border: 1px solid rgba(110,231,255,.45); color: #6ee7ff; background: rgba(110,231,255,.08); }
.shot { width: 912px; border-radius: 22px; border: 1px solid rgba(255,255,255,.13);
        box-shadow: 0 40px 90px rgba(0,0,0,.65); margin-top: 46px; display: block; }
.caption { font-size: 30px; color: #7f92b0; margin-top: 26px; }
.row { display: flex; gap: 22px; align-items: flex-start; margin-top: 30px; }
.dot { width: 14px; height: 14px; border-radius: 50%; background: #6ee7ff; margin-top: 16px; flex: none; }
.item { font-size: 44px; line-height: 1.5; color: #d6e0f2; }
.strike { position: relative; color: #7a879e; }
.strike::after { content: ''; position: absolute; left: -6px; right: -6px; top: 52%;
                 height: 5px; background: #ff5d6c; border-radius: 3px; transform: rotate(-1.6deg); }
.stats { display: flex; gap: 26px; margin-top: 54px; }
.stat { flex: 1; background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.10);
        border-radius: 20px; padding: 30px 26px; }
.stat b { display: block; font-size: 62px; color: #fff; font-weight: 800; }
.stat span { font-size: 26px; color: #8fa2c0; }
.mono { font-family: "SF Mono", Menlo, monospace; font-size: 30px; color: #8ef0c0;
        background: rgba(0,0,0,.5); border: 1px solid rgba(142,240,192,.25); border-radius: 14px;
        padding: 22px 26px; margin-top: 16px; }
.foot { position: absolute; left: 84px; right: 84px; bottom: 90px; font-size: 28px; color: #6b7a94;
        display: flex; justify-content: space-between; }
.repo { font-size: 46px; color: #fff; font-weight: 700; margin-top: 40px; }
"""


def card(kicker, body, foot_left="TorrentSeedBox", foot_right="github.com/adep-top/TorrentSeedBox"):
    return """<!doctype html><html><head><meta charset="utf-8"><style>%s</style></head>
    <body><div class="card"><div class="grid"></div>%s
    <div class="foot"><span>%s</span><span>%s</span></div></div></body></html>""" % (
        BASE_CSS, body, foot_left, foot_right)


def b64(path):
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def build_cards(shots, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    s_top = os.path.join(shots, "00-top.png")
    s_apps = os.path.join(shots, "01-apps.png")
    s_alb = os.path.join(shots, "02-album.png")
    s_asset = os.path.join(shots, "03-assets.png")

    cards = []

    cards.append(("01-hook", card("T O R R E N T S E E D B O X", """
        <div class="kicker">NEW · Switch 远程控制台</div>
        <h1>把 Switch<br>变成一台<br><span class="hl">可以远程管理的机器</span></h1>
        <p class="sub">装机、传文件、回收素材、一键出片<br>全程坐在电脑前点鼠标</p>
    """)))

    cards.append(("02-pain", card("B E F O R E", """
        <div class="kicker">以前怎么做</div>
        <h2>每件事都要<br>把手柄拿起来</h2>
        <div class="row"><div class="dot"></div><div class="item strike">插 USB 线，开 MTP 拷素材</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">开 FTP，记 IP，自己数目录</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">装个游戏要守着进度条</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">换游戏得退出、回到主页、再点图标</div></div>
    """)))

    cards.append(("03-console", card("D A S H B O A R D", """
        <div class="kicker">现在</div>
        <h2>浏览器里一台<br>真正的控制台</h2>
        <img class="shot" src="%s">
        <div class="caption">设备在线 · 剩余 33.5 GB · 游戏库 68 个文件一键推装</div>
    """ % b64(s_top))))

    cards.append(("04-launch", card("O N E   C L I C K", """
        <div class="kicker">远程启动</div>
        <h2>点一下，<br>Switch 就换游戏</h2>
        <img class="shot" src="%s" style="max-height:760px;object-fit:cover;object-position:top">
        <div class="caption">179 个已装应用，每行一个「▶ 启动」；启动结果自动核对前台 TitleID</div>
    """ % b64(s_apps))))

    cards.append(("05-album", card("N O   C A B L E", """
        <div class="kicker">素材回收</div>
        <h2>相册不用插线<br>直接从网络读</h2>
        <img class="shot" src="%s" style="max-height:640px;object-fit:cover;object-position:top">
        <div class="stats">
          <div class="stat"><b>11</b><span>个文件 / 4.0 MB</span></div>
          <div class="stat"><b>2.2s</b><span>全部拉回本地</span></div>
        </div>
    """ % b64(s_alb))))

    cards.append(("06-compose", card("A U T O   C U T", """
        <div class="kicker">一键成片</div>
        <h2>图片 + 视频<br>自动剪成竖版</h2>
        <img class="shot" src="%s" style="max-height:560px;object-fit:cover;object-position:top">
        <div class="stats">
          <div class="stat"><b>22.1s</b><span>从选素材到出片</span></div>
          <div class="stat"><b>1080×1920</b><span>30fps · 直接发</span></div>
        </div>
        <div class="caption">模糊背景铺满 + 前景等比居中，横屏素材也不会变成一条细带</div>
    """ % b64(s_asset))))

    cards.append(("07-keepalive", card("A L W A Y S   O N", """
        <div class="kicker">保活</div>
        <h2>重启之后<br>不会一睡不醒</h2>
        <p class="sub">常驻 sysmodule 起来 3 秒后自己关掉自动休眠，<br>Wi-Fi 不掉，随时能被远程接管。</p>
        <div class="mono">boot: 已关闭自动休眠</div>
        <div class="mono">AWAKE set_rc=0x0 &nbsp; disabled=1</div>
    """)))

    cards.append(("08-honest", card("H O N E S T", """
        <div class="kicker">说清楚边界</div>
        <h2>做不到的<br>也写明白</h2>
        <div class="row"><div class="dot" style="background:#ff5d6c"></div><div class="item">游戏内自动截图 / 录屏 —— 系统只把这套接口给 qlaunch</div></div>
        <div class="row"><div class="dot" style="background:#ff5d6c"></div><div class="item">开机后的「选择用户」锁屏 —— 那一步在 sysmodule 之前</div></div>
        <p class="sub">素材靠手柄录制键 + 相册网络回收，<br>剩下全链路自动化。</p>
    """)))

    cards.append(("09-cta", card("O P E N   S O U R C E", """
        <div class="kicker">开源</div>
        <h1>一套代码<br><span class="hl">全部都在 GitHub</span></h1>
        <div class="repo">github.com/adep-top/TorrentSeedBox</div>
        <p class="sub">Switch 设备端 + Web 控制台 + 素材流水线<br>MIT License · 求个 Star ⭐</p>
    """)))

    paths = []
    for name, html in cards:
        fn = os.path.join(out_dir, name + ".html")
        with open(fn, "w") as f:
            f.write(html)
        paths.append((name, fn))
    return paths


class Tab:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=180)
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def render(paths, out_png):
    port = free_port()
    profile = "/tmp/cdp-promo"
    shutil.rmtree(profile, ignore_errors=True)
    proc = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--remote-debugging-port=%d" % port, "--user-data-dir=" + profile,
        "--window-size=%d,%d" % (W, H), "--force-device-scale-factor=2",
        "--allow-file-access-from-files", "--no-first-run", "--no-default-browser-check",
        "about:blank",
    ], stdout=open("/tmp/chrome-promo.log", "ab"), stderr=subprocess.STDOUT)
    try:
        t0 = time.time()
        while time.time() - t0 < 25:
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=2) as r:
                    targets = [x for x in json.loads(r.read()) if x.get("type") == "page"]
                if targets:
                    break
            except Exception:
                time.sleep(0.5)
        t = Tab(targets[0]["webSocketDebuggerUrl"])
        t.call("Page.enable")
        t.call("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=2, mobile=False)
        for name, fn in paths:
            t.call("Page.navigate", url="file://" + fn)
            time.sleep(1.6)
            r = t.call("Page.captureScreenshot", format="png",
                       clip={"x": 0, "y": 0, "width": W, "height": H, "scale": 2})
            dst = os.path.join(out_png, name + ".png")
            with open(dst, "wb") as f:
                f.write(base64.b64decode(r["data"]))
            print("card:", name)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="/tmp/shots")
    ap.add_argument("--out", default=os.path.expanduser("~/Movies/tseed-assets/_out/promo"))
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args()
    wd = os.path.join(args.out, "work")
    os.makedirs(wd, exist_ok=True)
    paths = build_cards(args.shots, os.path.join(wd, "html"))
    render(paths, wd)

    # 每张卡片一个缓慢推近的片段，再 xfade 串起来
    durations = [3.6, 4.4, 5.0, 5.6, 5.0, 5.6, 4.4, 5.0, 4.6]
    segs = []
    for (name, _), dur in zip(paths, durations):
        png = os.path.join(wd, name + ".png")
        seg = os.path.join(wd, name + ".mp4")
        frames = int(dur * args.fps)
        vf = ("scale=2160:-2,zoompan=z='min(1.0+0.0009*on,1.10)':x='iw/2-(iw/zoom/2)':"
              "y='ih/2-(ih/zoom/2)':d=%d:s=1080x1920:fps=%d,format=yuv420p" % (frames, args.fps))
        subprocess.run(["ffmpeg", "-y", "-loop", "1", "-i", png, "-t", str(dur),
                        "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                        "-pix_fmt", "yuv420p", seg],
                       check=True, capture_output=True)
        segs.append(seg)

    # concat（带淡入淡出用 xfade 太慢，这里用 0.25s 交叉溶解的简化版：直接 concat + 首尾 fade）
    lst = os.path.join(wd, "list.txt")
    with open(lst, "w") as f:
        for s in segs:
            f.write("file '%s'\n" % s)
    out = os.path.join(args.out, "TorrentSeedBox-Switch远程控制台-竖版.mp4")
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-vf", "fade=t=in:st=0:d=0.5,format=yuv420p",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "21",
                    "-movflags", "+faststart", out],
                   check=True, capture_output=True)
    print("OUT:", out, os.path.getsize(out))


if __name__ == "__main__":
    sys.exit(main())
