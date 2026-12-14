#!/usr/bin/env python3
"""Human Sense Super - DEMO MODE.

Runs the real Human Sense screens (index.html and the glasses HUD) with a scripted, made-up
scene, so you can try the app with no ESP32-CAM, no Wi-Fi sensing and no Bluetooth:

    python3 demo/demo_server.py            # then open http://127.0.0.1:8766
    python3 demo/demo_server.py 8766 64    # port, loop length in seconds

The scene loops: an empty room -> someone walks in (Wi-Fi only) -> the camera sees two people
-> one lies down -> a fall is detected and alarmed -> they get up -> the room clears.
Only the Python standard library is used. Nothing here touches real hardware.
"""
import json, math, os, random, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
LOOP = float(sys.argv[2]) if len(sys.argv) > 2 else 64.0
T0 = [time.time()]                 # scene start; POST /demo/restart sets it to now
LOG = []
LANES = ["ANT A", "ANT B", "LINK", "ACK"]
HZ = 25
THRESH, FLOOR = 5.1, 1.3

# made-up Bluetooth devices: (name, kind, icon, rssi at start, how it drifts)
BT_DEVICES = [
    ("Pixel 9", "phone", "phone", -48, 6), ("Galaxy Buds", "audio", "audio-headphones", -62, 4),
    ("Fitness Watch", "wearable", "watch", -55, 8), ("Living Room TV", "other", "video-display", -71, 2),
    ("Key Finder Tag", "other", "tag", -80, 3), ("Game Controller", "other", "input-gaming", -58, 2),
]


def scene(t):
    """What is happening at t seconds into the loop."""
    s = dict(presence=False, people=0, boxes=[], poses=[], side=0.0, shadow=0.0, close=0.0, fall=False)
    if 5 <= t < 15:                                    # walks in from the left, Wi-Fi only
        k = (t - 5) / 10
        s.update(presence=True, side=-0.7 + 1.1 * k, shadow=0.6, close=0.25 + 0.6 * k)
    elif 15 <= t < 25:                                 # camera sees two people
        sway = 0.02 * math.sin(t * 2)
        s.update(presence=True, people=2, side=0.2, shadow=0.5, close=0.9,
                 boxes=[[0.18 + sway, 0.12, 0.36 + sway, 0.95, 0.91], [0.58, 0.38, 0.80, 0.96, 0.84]],
                 poses=["standing", "sitting"])
    elif 25 <= t < 33:                                 # one lies down on purpose
        s.update(presence=True, people=1, side=0.1, shadow=0.4, close=0.7,
                 boxes=[[0.20, 0.62, 0.72, 0.90, 0.78]], poses=["lying"])
    elif 33 <= t < 34.5:                               # stands up again...
        s.update(presence=True, people=1, side=0.0, shadow=0.4, close=0.8,
                 boxes=[[0.40, 0.10, 0.56, 0.95, 0.90]], poses=["standing"])
    elif 34.5 <= t < 46:                               # ...and falls hard, staying down
        s.update(presence=True, people=1, side=-0.1, shadow=0.3, close=0.75,
                 boxes=[[0.28, 0.66, 0.80, 0.93, 0.74]], poses=["fallen"], fall=t >= 36)
    elif 46 <= t < 52:                                 # gets up and walks out to the right
        k = (t - 46) / 6
        s.update(presence=True, side=0.2 + 0.6 * k, shadow=-0.3, close=0.6 * (1 - k),
                 people=1 if t < 48 else 0, boxes=[[0.55, 0.12, 0.70, 0.95, 0.88]] if t < 48 else [],
                 poses=["standing"] if t < 48 else [])
    return s


class Sim:
    def __init__(self):
        self.ema, self.hist, self.wf, self.events = FLOOR, [], [], 0
        self.fall_t, self.last_logged = None, set()
        self.lock = threading.Lock()

    def tick(self, now):
        t = (now - T0[0]) % LOOP
        if t < 0.25:
            self.last_logged.clear()
        sc = scene(t)
        target = THRESH * (1.1 + sc["close"]) if sc["presence"] else FLOOR + 0.25 * math.sin(now * 0.7)
        self.ema += (target - self.ema) * 0.12 + random.uniform(-0.08, 0.08)
        self.hist = (self.hist + [round(self.ema, 3)])[-250:]
        amp = 1.0 if sc["presence"] else 0.25
        self.wf = (self.wf + [[round(random.uniform(-amp, amp), 2) for _ in LANES]])[-120:]

        def log_once(key, kind, text):
            if key not in self.last_logged:
                self.last_logged.add(key)
                self.events += kind == "motion"
                LOG.append({"t": now, "kind": kind, "text": text})
                del LOG[:-50]
        if 5 <= t < 6:
            log_once("in", "motion", "Someone APPROACHING in FRONT of you, on your LEFT (WiFi only, not on camera)")
        if 15 <= t < 16:
            log_once("cam", "motion", "2 people in view of the camera")
        if 25 <= t < 26:
            log_once("lie", "motion", "Someone is LYING DOWN in view of the camera")
        if sc["fall"] and "fall" not in self.last_logged:
            self.fall_t = now
            log_once("fall", "fall", "⚠ Possible FALL seen on camera: someone went down fast and stayed down")
        if 49 <= t < 50:
            log_once("out", "motion", "Someone LEAVING on your RIGHT (WiFi only, not on camera)")
        return t, sc

    def snapshot(self):
        now = time.time()
        with self.lock:
            t, sc = self.tick(now)
            ema = self.ema
            hist, wf, events = list(self.hist), list(self.wf), self.events
        bt_list = [{"kind": k if k in ("phone", "wearable") else "other", "maker": "", "rssi": r, "id": n[:8].upper(),
                    "name": n} for n, k, _, r, _ in BT_DEVICES]
        phones = sum(1 for d in BT_DEVICES if d[1] == "phone")
        fall_recent = self.fall_t and now - self.fall_t < 60
        return {
            "cam": {"ok": True, "err": "", "people": sc["people"], "person": sc["people"] > 0,
                    "conf": max([b[4] for b in sc["boxes"]], default=0.0), "ms": 120, "boxes": sc["boxes"],
                    "poses": sc["poses"], "fall_t": self.fall_t if fall_recent else None, "paused": 0,
                    "rssi": -58, "wifi_ch": 6, "wifi": sc["presence"]},
            "bt": {"ok": True, "people": 1 if sc["presence"] else 0, "low": 0, "high": 0, "phones": phones,
                   "wearables": 1, "other": len(BT_DEVICES) - phones - 1, "list": bt_list, "age": 1},
            "signal_dbm": -42, "ver": "demo",
            "cfg": {"alert": False, "router": "front", "swap": False, "background": True, "camera": "demo",
                    "camera_vflip": 0, "camera_hmirror": 0, "camera_led": 0, "theme": "neon"},
            "glasses": {"connected": True, "output": "glasses", "hud": True},
            "log": list(LOG), "timer_end": None, "timer_len": 0, "alarm_at": None, "ringing": None,
            "bt_list": bt_list,
            "defense": {"ok": True, "trackers": [], "cameras": [], "following": [], "new_count": 0,
                        "wifi_jam": "ok", "ble_flood": False, "note": "0 tracker(s), 0 camera(s) seen"},
            "alert_status": "demo mode", "power": {"ok": False}, "cam_led": 0,
            "side": round(sc["side"], 3), "shadow": round(sc["shadow"], 3),
            "trend": 0.3 if sc["presence"] else -0.1, "closeness": round(sc["close"], 3),
            "state": "PRESENCE" if sc["presence"] else "CLEAR", "presence": sc["presence"],
            "cal_left": 0, "cal_total": 15, "now": round(ema, 2), "floor": FLOOR,
            "peak": round(max(hist), 2) if hist else 0, "threshold": THRESH, "margin": round(THRESH - ema, 2),
            "signal": [-44, -41, -40, -42], "replies": 60, "iface": "demo", "sens": "med", "events": events,
            "history": hist, "waterfall": wf, "lanes": LANES, "hz": HZ,
        }


SIM = Sim()


def bt_all():
    now = time.time()
    out = []
    for i, (name, kind, icon, rssi, drift) in enumerate(BT_DEVICES):
        r = round(rssi + drift * math.sin(now / 3 + i))
        out.append({"addr": "DE:M0:00:00:00:%02X" % i, "name": name, "alias": name, "kind": kind, "maker": "",
                    "icon": icon, "paired": i == 0, "connected": i in (0, 1), "trusted": i == 0, "txpower": None,
                    "addr_type": "random" if i else "public", "cls": None, "appearance": None,
                    "services": ["Generic access", "Generic attribute"], "makers": [], "tracker": None,
                    "camera": False, "rssi": r, "raw": r, "ft": round(10 ** ((-59 - r) / 25) * 3.28, 1),
                    "ft_lo": 0.5, "ft_hi": 0.2, "trend": round(math.cos(now / 3 + i), 2), "seen_s": 300 + i * 40,
                    "ago_s": 0.8})
    return {"scanning": True, "devices": out}


def cam_svg():
    """A drawn stand-in for the camera picture: silhouettes where the scripted people are."""
    sc = scene((time.time() - T0[0]) % LOOP)
    W, H = 640, 480
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
             '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1d2733"/>'
             '<stop offset=".62" stop-color="#26313d"/><stop offset=".62" stop-color="#3a3128"/>'
             '<stop offset="1" stop-color="#2a231d"/></linearGradient></defs>',
             f'<rect width="{W}" height="{H}" fill="url(#g)"/>',
             '<rect x="430" y="70" width="120" height="200" fill="#2f3a46" stroke="#3d4a58"/>',
             '<text x="12" y="470" fill="#7f8c99" font-family="monospace" font-size="14">DEMO CAMERA (drawn, not real)</text>']
    for (x1, y1, x2, y2, _), pose in zip(sc["boxes"], sc["poses"]):
        x1, y1, x2, y2 = x1 * W, y1 * H, x2 * W, y2 * H
        c = "#5b6b7b"
        if pose in ("lying", "fallen"):
            cy = (y1 + y2) / 2
            parts.append(f'<circle cx="{x1 + 18}" cy="{cy}" r="16" fill="{c}"/>'
                         f'<rect x="{x1 + 34}" y="{cy - 14}" width="{x2 - x1 - 40}" height="28" rx="12" fill="{c}"/>')
        else:
            cx, h = (x1 + x2) / 2, y2 - y1
            parts.append(f'<circle cx="{cx}" cy="{y1 + h * 0.08}" r="{h * 0.07}" fill="{c}"/>'
                         f'<rect x="{cx - h * 0.09}" y="{y1 + h * 0.16}" width="{h * 0.18}" height="{h * 0.44}" rx="10" fill="{c}"/>'
                         f'<rect x="{cx - h * 0.08}" y="{y1 + h * 0.58}" width="{h * 0.06}" height="{h * 0.4}" fill="{c}"/>'
                         f'<rect x="{cx + h * 0.02}" y="{y1 + h * 0.58}" width="{h * 0.06}" height="{h * 0.4}" fill="{c}"/>')
    parts.append("</svg>")
    return "".join(parts).encode()


FILES = {"/": "index.html", "/index.html": "index.html", "/hud": "hud.html", "/hud.html": "hud.html",
         "/icon.svg": "icon.svg", "/icon.png": "icon.png", "/whobee.svg": "whobee.svg"}
TYPES = {".html": "text/html; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in FILES:
            name = FILES[path]
            with open(os.path.join(ROOT, name), "rb") as f:
                return self._send(200, f.read(), TYPES[os.path.splitext(name)[1]])
        if path in ("/stream",):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"data: " + json.dumps(SIM.snapshot()).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                return
        if path == "/state":
            s = SIM.snapshot()
            return self._send(200, json.dumps({k: s[k] for k in ("state", "presence", "events")}).encode(),
                              "application/json")
        if path == "/bt/all":
            return self._send(200, json.dumps(bt_all()).encode(), "application/json")
        if path.startswith("/bt/find/"):
            addr = path.rsplit("/", 1)[1]
            dev = next((d for d in bt_all()["devices"] if d["addr"] == addr), None)
            return self._send(200, json.dumps({"device": dev}).encode(), "application/json")
        if path == "/hud/info":
            return self._send(200, json.dumps({"battery": 82, "show": True, "theme": "neon"}).encode(),
                              "application/json")
        if path.startswith("/demo/") and path.count("/") == 2 and path.endswith(".html"):
            f = os.path.join(ROOT, "demo", os.path.basename(path))
            if os.path.isfile(f):
                with open(f, "rb") as fh:
                    return self._send(200, fh.read(), TYPES[".html"])
        if path in ("/cam.jpg", "/live"):
            return self._send(200, cam_svg(), "image/svg+xml")
        self._send(404, b"not in demo", "text/plain")

    def do_POST(self):
        if self.path == "/demo/restart":
            T0[0] = time.time()
            LOG.clear()
            SIM.fall_t = None
        self._send(200, b"ok", "text/plain")     # every button "works" but changes nothing in the demo


if __name__ == "__main__":
    print(f"Human Sense Super demo: http://127.0.0.1:{PORT}  (glasses HUD: http://127.0.0.1:{PORT}/hud#preview)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
