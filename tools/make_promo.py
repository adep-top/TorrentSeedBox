#!/usr/bin/env python3
"""TorrentSeedBox 新版本特性推广片 —— 全代码生成（HTML 卡片 → Chrome 截图 → ffmpeg 合成）。

没有任何文生视频模型参与：所有画面由 HTML/CSS 排版 + 真实控制台截图拼出来。

两种版式各自独立设计，不是把一个版缩放/加边框得到另一个：
  竖版 1080x1920：单列上中下（抖音 / 视频号 / 小红书）
  横版 1920x1080：左文右图双栏（B 站 / YouTube）

用法：
  python3 tools/make_promo.py --shots /tmp/shots --layout v
  python3 tools/make_promo.py --shots /tmp/shots --layout h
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
SIZES = {"v": (1080, 1920), "h": (1920, 1080)}
SUFFIX = {"v": "竖版", "h": "横版"}

SHARED_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: #05070b; }
.card {
  position: relative; overflow: hidden;
  background:
    radial-gradient(1200px 700px at 80% -10%, rgba(76,141,255,.28), transparent 60%),
    radial-gradient(900px 600px at -10% 100%, rgba(110,231,255,.16), transparent 60%),
    linear-gradient(180deg, #070b12 0%, #05070b 100%);
  color: #e8eefc;
  font-family: "PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif;
  display: flex; flex-direction: column; justify-content: center;
}
.grid { position: absolute; inset: 0;
  background-image: linear-gradient(rgba(255,255,255,.045) 1px, transparent 1px),
                    linear-gradient(90deg, rgba(255,255,255,.045) 1px, transparent 1px);
  background-size: 60px 60px; mask-image: radial-gradient(circle at 50% 40%, #000 55%, transparent 85%); }
.kicker { letter-spacing: .28em; color: #6ee7ff; font-weight: 600; }
h1 .hl { background: linear-gradient(92deg, #6ee7ff, #4c8dff 55%, #a78bfa);
         -webkit-background-clip: text; background-clip: text; color: transparent; }
.badge { display: inline-block; border-radius: 999px;
         border: 1px solid rgba(110,231,255,.45); color: #6ee7ff; background: rgba(110,231,255,.08); }
.shot { border: 1px solid rgba(255,255,255,.13);
        box-shadow: 0 40px 90px rgba(0,0,0,.65); display: block; }
.row { display: flex; align-items: flex-start; }
.dot { border-radius: 50%; background: #6ee7ff; flex: none; }
.strike { position: relative; color: #7a879e; }
.strike::after { content: ''; position: absolute; left: -6px; right: -6px; top: 52%;
                 height: 5px; background: #ff5d6c; border-radius: 3px; transform: rotate(-1.6deg); }
.stat b { display: block; color: #fff; font-weight: 800; }
.stat span { color: #8fa2c0; }
.mono { font-family: "SF Mono", Menlo, monospace; color: #8ef0c0;
        background: rgba(0,0,0,.5); border: 1px solid rgba(142,240,192,.25); }
.repo { color: #fff; font-weight: 700; }
.foot { position: absolute; color: #6b7a94; display: flex; justify-content: space-between; }
"""

CSS_V = SHARED_CSS + """
.card { width: 1080px; height: 1920px; padding: 120px 84px; }
.kicker { font-size: 34px; margin-bottom: 34px; }
h1 { font-size: 96px; line-height: 1.12; font-weight: 800; letter-spacing: -.02em; }
h2 { font-size: 76px; line-height: 1.18; font-weight: 800; }
p.sub { font-size: 40px; line-height: 1.55; color: #9fb0cc; margin-top: 34px; }
.badge { padding: 12px 26px; font-size: 30px; }
.shot { width: 912px; border-radius: 22px; margin-top: 46px; }
.caption { font-size: 30px; color: #7f92b0; margin-top: 26px; }
.row { gap: 22px; margin-top: 30px; }
.dot { width: 14px; height: 14px; margin-top: 16px; }
.item { font-size: 44px; line-height: 1.5; color: #d6e0f2; }
.stats { display: flex; gap: 26px; margin-top: 54px; }
.stat { flex: 1; background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.10);
        border-radius: 20px; padding: 30px 26px; }
.stat b { font-size: 62px; }
.stat span { font-size: 26px; }
.mono { font-size: 30px; border-radius: 14px; padding: 22px 26px; margin-top: 16px; }
.repo { font-size: 46px; margin-top: 40px; }
.foot { left: 84px; right: 84px; bottom: 90px; font-size: 28px; }
"""

# 横版：左文右图双栏，右侧可以是截图、终端面板或大数字卡
CSS_H = SHARED_CSS + """
.card { width: 1920px; height: 1080px; padding: 76px 96px 96px; }
.wrap { display: flex; gap: 72px; align-items: center; height: 100%; }
.left { flex: 0 0 800px; }
.right { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: center; }
.kicker { font-size: 28px; margin-bottom: 26px; }
h1 { font-size: 78px; line-height: 1.14; font-weight: 800; letter-spacing: -.02em; }
h2 { font-size: 64px; line-height: 1.18; font-weight: 800; }
p.sub { font-size: 30px; line-height: 1.6; color: #9fb0cc; margin-top: 26px; }
.badge { padding: 10px 22px; font-size: 24px; }
.shot { width: 100%; border-radius: 16px; max-height: 860px; object-fit: cover; object-position: top; }
.stack { position: relative; height: 840px; }
.stack img { position: absolute; border-radius: 16px; border: 1px solid rgba(255,255,255,.14);
             box-shadow: 0 50px 110px rgba(0,0,0,.7); }
.stack .a { width: 78%; left: 0; top: 0; }
.stack .b { width: 70%; right: 0; bottom: 0; }
.caption { font-size: 25px; color: #7f92b0; margin-top: 18px; }
.row { gap: 18px; margin-top: 22px; }
.dot { width: 12px; height: 12px; margin-top: 12px; }
.item { font-size: 32px; line-height: 1.5; color: #d6e0f2; }
.stats { display: flex; gap: 18px; margin-top: 34px; }
.stat { flex: 1; background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.10);
        border-radius: 16px; padding: 22px 20px; }
.stat b { font-size: 48px; }
.stat span { font-size: 21px; }
.mono { font-size: 26px; border-radius: 12px; padding: 18px 22px; margin-top: 12px; }
.repo { font-size: 40px; margin-top: 28px; }
.foot { left: 96px; right: 96px; bottom: 34px; font-size: 22px; }

.panel { background: rgba(10,16,26,.92); border: 1px solid rgba(255,255,255,.12);
         border-radius: 18px; padding: 34px 36px; box-shadow: 0 40px 90px rgba(0,0,0,.6); }
.panel .hdr { font-size: 24px; color: #8fa2c0; letter-spacing: .12em; margin-bottom: 22px; }
.panel .line { font-family: "SF Mono", Menlo, monospace; font-size: 26px; line-height: 1.85; color: #c9d6ea; }
.panel .line .no { color: #ff5d6c; }
.panel .line .ok { color: #8ef0c0; }
.panel .big { font-size: 96px; font-weight: 800; color: #fff; line-height: 1.1; }
.panel .biglab { font-size: 26px; color: #8fa2c0; margin-top: 8px; }
"""


def card(layout, body, foot_left="TorrentSeedBox", foot_right="github.com/adep-top/TorrentSeedBox"):
    css = CSS_V if layout == "v" else CSS_H
    return """<!doctype html><html><head><meta charset="utf-8"><style>%s</style></head>
    <body><div class="card"><div class="grid"></div>%s
    <div class="foot"><span>%s</span><span>%s</span></div></div></body></html>""" % (
        css, body, foot_left, foot_right)


def split(left, right):
    return '<div class="wrap"><div class="left">%s</div><div class="right">%s</div></div>' % (left, right)


def b64(path):
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def _shots(shots):
    return {k: os.path.join(shots, v) for k, v in {
        "top": "00-top.png", "apps": "01-apps.png",
        "alb": "02-album.png", "asset": "03-assets.png"}.items()}


def build_cards_v(shots, out_dir):
    s = _shots(shots)
    cards = []
    cards.append(("01-hook", card("v", """
        <div class="kicker">NEW · Switch 远程控制台</div>
        <h1>把 Switch<br>变成一台<br><span class="hl">可以远程管理的机器</span></h1>
        <p class="sub">装机、传文件、回收素材、一键出片<br>全程坐在电脑前点鼠标</p>
    """)))
    cards.append(("02-pain", card("v", """
        <div class="kicker">以前怎么做</div>
        <h2>每件事都要<br>把手柄拿起来</h2>
        <div class="row"><div class="dot"></div><div class="item strike">插 USB 线，开 MTP 拷素材</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">开 FTP，记 IP，自己数目录</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">装个游戏要守着进度条</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">换游戏得退出、回到主页、再点图标</div></div>
    """)))
    cards.append(("03-console", card("v", """
        <div class="kicker">现在</div>
        <h2>浏览器里一台<br>真正的控制台</h2>
        <img class="shot" src="%s">
        <div class="caption">设备在线 · 剩余 33.5 GB · 游戏库 68 个文件一键推装</div>
    """ % b64(s["top"]))))
    cards.append(("04-launch", card("v", """
        <div class="kicker">远程启动</div>
        <h2>点一下，<br>Switch 就换游戏</h2>
        <img class="shot" src="%s" style="max-height:760px;object-fit:cover;object-position:top">
        <div class="caption">179 个已装应用，每行一个「▶ 启动」；启动结果自动核对前台 TitleID</div>
    """ % b64(s["apps"]))))
    cards.append(("05-album", card("v", """
        <div class="kicker">素材回收</div>
        <h2>相册不用插线<br>直接从网络读</h2>
        <img class="shot" src="%s" style="max-height:640px;object-fit:cover;object-position:top">
        <div class="stats">
          <div class="stat"><b>11</b><span>个文件 / 4.0 MB</span></div>
          <div class="stat"><b>2.2s</b><span>全部拉回本地</span></div>
        </div>
    """ % b64(s["alb"]))))
    cards.append(("06-compose", card("v", """
        <div class="kicker">一键成片</div>
        <h2>图片 + 视频<br>自动剪成竖版</h2>
        <img class="shot" src="%s" style="max-height:560px;object-fit:cover;object-position:top">
        <div class="stats">
          <div class="stat"><b>22.1s</b><span>从选素材到出片</span></div>
          <div class="stat"><b>1080×1920</b><span>30fps · 直接发</span></div>
        </div>
        <div class="caption">模糊背景铺满 + 前景等比居中，横屏素材也不会变成一条细带</div>
    """ % b64(s["asset"]))))
    cards.append(("07-keepalive", card("v", """
        <div class="kicker">保活</div>
        <h2>重启之后<br>不会一睡不醒</h2>
        <p class="sub">常驻 sysmodule 起来 3 秒后自己关掉自动休眠，<br>Wi-Fi 不掉，随时能被远程接管。</p>
        <div class="mono">boot: 已关闭自动休眠</div>
        <div class="mono">AWAKE set_rc=0x0 &nbsp; disabled=1</div>
    """)))
    cards.append(("08-honest", card("v", """
        <div class="kicker">说清楚边界</div>
        <h2>做不到的<br>也写明白</h2>
        <div class="row"><div class="dot" style="background:#ff5d6c"></div><div class="item">游戏内自动截图 / 录屏 —— 系统只把这套接口给 qlaunch</div></div>
        <div class="row"><div class="dot" style="background:#ff5d6c"></div><div class="item">开机后的「选择用户」锁屏 —— 那一步在 sysmodule 之前</div></div>
        <p class="sub">素材靠手柄录制键 + 相册网络回收，<br>剩下全链路自动化。</p>
    """)))
    cards.append(("09-cta", card("v", """
        <div class="kicker">开源</div>
        <h1>一套代码<br><span class="hl">全部都在 GitHub</span></h1>
        <div class="repo">github.com/adep-top/TorrentSeedBox</div>
        <p class="sub">Switch 设备端 + Web 控制台 + 素材流水线<br>MIT License · 求个 Star ⭐</p>
    """)))
    return cards


def build_cards_h(shots, out_dir):
    """横版：左文右图，右侧每张卡单独构图（截图 / 终端面板 / 大数字），不是竖版套壳。"""
    s = _shots(shots)
    cards = []

    cards.append(("01-hook", card("h", split("""
        <div class="kicker">NEW · Switch 远程控制台</div>
        <h1>把 Switch 变成<br><span class="hl">可以远程管理的机器</span></h1>
        <p class="sub">装机、传文件、回收素材、一键出片，<br>全程坐在电脑前点鼠标。</p>
        <div class="stats">
          <div class="stat"><b>179</b><span>个应用可远程启动</span></div>
          <div class="stat"><b>22.1s</b><span>11 个素材出成片</span></div>
        </div>
    """, '<div class="stack"><img class="a" src="%s"><img class="b" src="%s"></div>' % (
        b64(s["top"]), b64(s["apps"]))))))

    cards.append(("02-pain", card("h", split("""
        <div class="kicker">以前怎么做</div>
        <h2>每件事都要<br>把手柄拿起来</h2>
        <div class="row"><div class="dot"></div><div class="item strike">插 USB 线，开 MTP 拷素材</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">开 FTP，记 IP，自己数目录</div></div>
        <div class="row"><div class="dot"></div><div class="item strike">换游戏：退回主页，再点图标</div></div>
    """, """<div class="panel">
        <div class="hdr">O L D &nbsp; W A Y</div>
        <div class="line"><span class="no">✗</span> 拔卡 / 插线 / 找目录</div>
        <div class="line"><span class="no">✗</span> 拷贝中途断了要重来</div>
        <div class="line"><span class="no">✗</span> 相册还得一张张翻</div>
        <div class="line"><span class="no">✗</span> 想换个游戏，人必须在机器前</div>
        <div style="margin-top:26px" class="big">4 步</div>
        <div class="biglab">每件事都要人到机器前操作一次</div>
    </div>"""))))

    cards.append(("03-console", card("h", split("""
        <div class="kicker">现在</div>
        <h2>浏览器里一台<br>真正的控制台</h2>
        <p class="sub">设备状态、剩余空间、已装应用、相册、素材库，<br>全在一页里。</p>
        <div class="mono">10.0.99.229 &nbsp; online &nbsp; v27</div>
    """, '<img class="shot" src="%s">' % b64(s["top"])))))

    cards.append(("04-launch", card("h", split("""
        <div class="kicker">远程启动</div>
        <h2>点一下，<br>Switch 就换游戏</h2>
        <p class="sub">179 个已装应用，每行一个「▶ 启动」；<br>启动结果自动核对前台 TitleID。</p>
        <div class="badge">applet 侧发起 · 系统受理</div>
    """, '<img class="shot" src="%s" style="max-height:820px">' % b64(s["apps"])))))

    cards.append(("05-album", card("h", split("""
        <div class="kicker">素材回收</div>
        <h2>相册不用插线<br>直接从网络读</h2>
        <p class="sub">点日期目录，整天的截图和录像一次性拉回本地。</p>
        <div class="stats">
          <div class="stat"><b>11</b><span>个文件 / 4.0 MB</span></div>
          <div class="stat"><b>2.2s</b><span>全部拉回</span></div>
        </div>
    """, '<img class="shot" src="%s" style="max-height:800px">' % b64(s["alb"])))))

    cards.append(("06-compose", card("h", split("""
        <div class="kicker">一键成片</div>
        <h2>图片 + 视频<br>自动剪成竖版</h2>
        <p class="sub">模糊背景铺满 + 前景等比居中，横屏素材也不会变成一条细带。</p>
        <div class="stats">
          <div class="stat"><b>22.1s</b><span>选素材到出片</span></div>
          <div class="stat"><b>1080×1920</b><span>30fps · 可直接发</span></div>
        </div>
    """, '<img class="shot" src="%s" style="max-height:800px">' % b64(s["asset"])))))

    cards.append(("07-keepalive", card("h", split("""
        <div class="kicker">保活</div>
        <h2>重启之后<br>不会一睡不醒</h2>
        <p class="sub">常驻 sysmodule 起来 3 秒后自己关掉自动休眠，<br>Wi-Fi 不掉，随时能被远程接管。</p>
    """, """<div class="panel">
        <div class="hdr">sys25.log</div>
        <div class="line"><span class="ok">boot:</span> 已关闭自动休眠</div>
        <div class="line"><span class="ok">boot:</span> 已关闭自动休眠</div>
        <div class="line"><span class="ok">boot:</span> 已关闭自动休眠</div>
        <div class="line" style="color:#8fa2c0">AWAKE set_rc=0x0 &nbsp; disabled=1</div>
        <div style="margin-top:26px" class="big">3 次</div>
        <div class="biglab">连续三次开机都自愈成功</div>
    </div>"""))))

    cards.append(("08-honest", card("h", split("""
        <div class="kicker">说清楚边界</div>
        <h2>做不到的<br>也写明白</h2>
        <p class="sub">素材靠手柄录制键 + 相册网络回收，<br>剩下全链路自动化。</p>
    """, """<div class="panel">
        <div class="hdr">L I M I T S</div>
        <div class="line"><span class="no">✗</span> 游戏内自动截图 / 录屏</div>
        <div class="line" style="color:#8fa2c0;padding-left:34px">系统只把这套接口给 qlaunch</div>
        <div class="line" style="margin-top:14px"><span class="no">✗</span> 开机后的「选择用户」锁屏</div>
        <div class="line" style="color:#8fa2c0;padding-left:34px">那一步在 sysmodule 之前</div>
        <div class="line" style="margin-top:14px"><span class="ok">✓</span> 其余装机 / 传文件 / 回收 / 出片</div>
        <div class="line" style="color:#8fa2c0;padding-left:34px">全部无人值守</div>
    </div>"""))))

    cards.append(("09-cta", card("h", split("""
        <div class="kicker">开源</div>
        <h1>一套代码<br><span class="hl">全部都在 GitHub</span></h1>
        <div class="repo">github.com/adep-top/TorrentSeedBox</div>
        <p class="sub">Switch 设备端 + Web 控制台 + 素材流水线<br>MIT License · 求个 Star ⭐</p>
    """, """<div class="panel" style="text-align:center">
        <div class="hdr">M I T &nbsp; L I C E N S E</div>
        <div class="big" style="font-size:64px;line-height:1.25">github.com/<br>adep-top/<br>TorrentSeedBox</div>
        <div class="biglab" style="margin-top:18px">设备端 C + 控制台 Python · 1500+ 行</div>
    </div>"""))))

    return cards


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


def render(paths, out_png, W, H):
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


def encode(paths, wd, out, W, H, fps):
    durations = [3.6, 4.4, 5.0, 5.6, 5.0, 5.6, 4.4, 5.0, 4.6]
    segs = []
    for (name, _), dur in zip(paths, durations):
        png = os.path.join(wd, name + ".png")
        seg = os.path.join(wd, name + ".mp4")
        frames = int(dur * fps)
        vf = ("scale=%d:-2,zoompan=z='min(1.0+0.0009*on,1.10)':x='iw/2-(iw/zoom/2)':"
              "y='ih/2-(ih/zoom/2)':d=%d:s=%dx%d:fps=%d,format=yuv420p" % (
                  W * 2, frames, W, H, fps))
        subprocess.run(["ffmpeg", "-y", "-loop", "1", "-i", png, "-t", str(dur),
                        "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                        "-pix_fmt", "yuv420p", seg],
                       check=True, capture_output=True)
        segs.append(seg)

    lst = os.path.join(wd, "list.txt")
    with open(lst, "w") as f:
        for s in segs:
            f.write("file '%s'\n" % s)
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-vf", "fade=t=in:st=0:d=0.5,format=yuv420p",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "21",
                    "-movflags", "+faststart", out],
                   check=True, capture_output=True)
    print("OUT:", out, os.path.getsize(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="/tmp/shots")
    ap.add_argument("--out", default=os.path.expanduser("~/Movies/tseed-assets/_out/promo"))
    ap.add_argument("--layout", choices=["v", "h", "both"], default="both")
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args()

    layouts = ["v", "h"] if args.layout == "both" else [args.layout]
    for lay in layouts:
        W, H = SIZES[lay]
        wd = os.path.join(args.out, "work-" + lay)
        os.makedirs(wd, exist_ok=True)
        cards = build_cards_v(args.shots, os.path.join(wd, "html")) if lay == "v" \
            else build_cards_h(args.shots, os.path.join(wd, "html"))
        paths = []
        for name, html in cards:
            fn = os.path.join(wd, "html", name + ".html")
            os.makedirs(os.path.dirname(fn), exist_ok=True)
            with open(fn, "w") as f:
                f.write(html)
            paths.append((name, fn))
        render(paths, wd, W, H)
        out = os.path.join(args.out, "TorrentSeedBox-Switch远程控制台-%s.mp4" % SUFFIX[lay])
        encode(paths, wd, out, W, H, args.fps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
