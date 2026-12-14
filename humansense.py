#!/usr/bin/env python3
"""Human Sense Super - made by Whobeefpv & Claude for Legion Go S and Android.
WiFi motion sensing for the Legion Go S.

Inspired by the "Human Sense" page of SquachWatch-CYD. The device keeps
talking to the router (small pings, ~40/s) and watches how the received
signal on each antenna wobbles. An empty room gives a steady signal; a
person moving between the device and the router makes it jump around.

Runs a small local web page on 127.0.0.1 only. Exits on its own when no
window has been open for a while, which also stops the pings.
"""
import glob
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
SAMPLE_HZ = 25
PING_HZ = 60
DEBOUNCE = 4                  # samples above trigger before PRESENCE (filters single glitches)
ADAPT_AFTER = 10.0            # seconds of calm before the empty-room level slowly re-learns
WINDOW = SAMPLE_HZ            # 1 second of samples per motion estimate
CAL_SECONDS = 15
HOLD_SECONDS = 2.0            # keep PRESENCE up this long after motion stops
HISTORY_SECONDS = 30
IDLE_EXIT_SECONDS = 90
SENS = {"low": 6.0, "med": 4.0, "high": 2.5, "max": 1.6}   # spread multipliers
P95_MUL = {"low": 1.6, "med": 1.25, "high": 1.05, "max": 0.85}  # x the empty room's biggest normal wobble
VERSION = str(time.time())
SETTINGS_FILE = os.path.join(HERE, "settings.json")
ALERT_DELAY = 1.5        # let direction settle before alerting
ALERT_COOLDOWN = 20.0    # at most one phone alert per this many seconds

# ESP32-CAM person detection (camsense.py runs in the app's own .venv with OpenCV)
CAM_PY = os.path.join(HERE, ".venv", "bin", "python")
CAM_SCRIPT = os.path.join(HERE, "camsense.py")
CAM_PREVIEW = os.path.join(HERE, "cam_latest.jpg")
WHOBEE_LAUNCH = os.path.expanduser("~/Applications/WhobeeFPV/launch.sh")   # the FPV receiver app
WHOBEE_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "whobee.svg")
CAM_VOTES = 3            # look at the last 3 frames...
CAM_NEED = 2             # ...and call it a person when 2 of them show one (filters one-frame mistakes)
CAM_STALE = 6.0          # seconds without a frame before the camera counts as offline


def load_settings():
    cfg = {"alert": False, "router": "front", "swap": False, "background": False,
           "camera": "http://esp32cam.local",
           "camera_vflip": 0, "camera_hmirror": 1, "camera_led": 0}   # this camera is mounted upside down
    try:
        with open(SETTINGS_FILE) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_settings(cfg):
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(cfg, f)
    except OSError:
        pass


UNIT_NAME = "humansense.service"
UNIT_TEXT = f"""[Unit]
Description=Human Sense Super background motion sensor
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 {os.path.join(HERE, "humansense.py")}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def set_autostart(on):
    """Start Human Sense Super at login (systemd user service) or stop doing so."""
    unit_dir = os.path.expanduser("~/.config/systemd/user")
    try:
        if on:
            os.makedirs(unit_dir, exist_ok=True)
            with open(os.path.join(unit_dir, UNIT_NAME), "w") as f:
                f.write(UNIT_TEXT)
            subprocess.run(["systemctl", "--user", "daemon-reload"], timeout=10)
            subprocess.run(["systemctl", "--user", "enable", UNIT_NAME], capture_output=True, timeout=10)
        else:
            subprocess.run(["systemctl", "--user", "disable", UNIT_NAME], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def kdeconnect_ping(msg):
    """Shows msg as a notification on every reachable KDE Connect device. Returns names reached."""
    try:
        out = subprocess.run(["kdeconnect-cli", "--list-available"], capture_output=True, text=True, timeout=8).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    reached = []
    for line in out.splitlines():
        m = re.match(r"-\s*(.+?):\s*([0-9a-zA-Z_]+)", line)
        if not m:
            continue
        try:
            subprocess.run(["kdeconnect-cli", "-d", m.group(2), "--ping-msg", msg],
                           capture_output=True, timeout=10)
            reached.append(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    return reached
LANES = ["ANT A", "ANT B", "LINK", "ACK"]


def wifi_iface():
    try:
        out = subprocess.run(["iw", "dev"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return None
    name = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Interface "):
            name = line.split()[1]
        elif line == "type managed" and name:
            return name
    return name


def gateway(iface):
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if p[0] == iface and p[1] == "00000000":
                    g = int(p[2], 16)
                    return socket.inet_ntoa(g.to_bytes(4, "little"))
    except OSError:
        pass
    return None


# ---- Bluetooth "people nearby" guess ---------------------------------------
# Counts personal gadgets (phones, watches, earbuds) seen over Bluetooth and
# turns that into a rough people estimate. Paired devices (yours) are skipped.
BT_SCAN_ON, BT_SCAN_OFF = 8, 12        # seconds: scan duty cycle
BT_MIN_RSSI = -88
PHONE_MFR = {76: "Apple", 117: "Samsung", 224: "Google", 911: "Xiaomi", 637: "Huawei", 1255: "OnePlus"}
WEAR_MFR = {135: "Garmin", 343: "Amazfit", 0x0171: "Amazon", 0x0310: "Fitbit"}
PHONE_WORDS = ("iphone", "galaxy", "pixel", "phone", "oneplus", "moto", "redmi")
WEAR_WORDS = ("watch", "band", "airpods", "buds", "beats", "fit", "headphone", "earbud", "wh-", "wf-")
FIXED_WORDS = ("series", "tv", "printer", "roku", "echo", "speaker", "stereo", "soundbar", "bulb", "plug", "cam")


# ---- DEFENSE: passive tracker / surveillance detection --------------------
# All passive: it only LISTENS for broadcasts devices already send. No attacks.
# Tracker service UUIDs (16-bit): Apple Find My / AirTag, Tile, Samsung SmartTag, Chipolo.
TRACKER_UUID = {"fd44": ("AirTag / Find My", "possible"), "feed": ("Tile tracker", "high"),
                "feec": ("Tile tracker", "high"), "fd84": ("Tile tracker", "high"),
                "fd5a": ("Samsung SmartTag", "high"), "fe33": ("Chipolo", "high"),
                "fd6f": ("contact-tracing beacon", "low")}
TRACKER_WORDS = {"airtag": ("AirTag", "high"), "tile": ("Tile tracker", "high"),
                 "smarttag": ("Samsung SmartTag", "high"), "chipolo": ("Chipolo", "high"),
                 "pebblebee": ("Pebblebee tracker", "high")}
# Surveillance gear names (Flock cameras, body cams, camera glasses, consumer cams).
CAMERA_WORDS = ("flock", "axon", "bodycam", "body cam", "body-worn", "motorola si", "watchguard",
                "ray-ban", "rayban", "meta view", "frame by meta", "gopro", "insta360",
                "wyze", "arlo", "ring", "nest cam", "reolink", "blink ", "eufycam")


# ---- BLUETOOTH TABLE + FINDER ----------------------------------------------
BT_FIND = {"addr": None, "until": 0.0}      # finder open on one device: scan non-stop for fast updates
MFR_NAMES = {76: "Apple", 6: "Microsoft", 117: "Samsung", 224: "Google", 89: "Nordic Semiconductor",
             301: "Sony", 911: "Xiaomi", 637: "Huawei", 1255: "OnePlus", 135: "Garmin", 343: "Amazfit",
             0x0171: "Amazon", 0x0310: "Fitbit", 0x0499: "Ruuvi", 0x02e5: "Espressif", 0x000f: "Broadcom",
             0x001d: "Qualcomm", 0x0002: "Intel", 0x0059: "Nordic Semiconductor", 0x038f: "Xiaomi",
             0x0157: "Huami", 0x0075: "Samsung", 0x00e0: "Google", 0x0087: "Garmin", 0x0131: "Cypress",
             0x0046: "MediaTek", 0x05a7: "Sonos", 0x0822: "Logitech", 0x0006: "Microsoft",
             0x0ca5: "Bose", 0x009e: "Bose", 0x0310: "Fitbit", 0x0499: "Ruuvi", 0x004c: "Apple"}
UUID_NAMES = {"180f": "Battery", "180a": "Device information", "1812": "Keyboard / mouse / controller (HID)",
              "1800": "Generic access", "1801": "Generic attribute", "180d": "Heart rate", "1816": "Cycling",
              "1814": "Running", "181c": "User data", "110b": "Audio playback (A2DP)", "110a": "Audio source",
              "110e": "Remote control (AVRCP)", "110c": "Remote control target", "111e": "Hands-free calls",
              "1108": "Headset", "111f": "Hands-free gateway", "1124": "HID (classic)", "1105": "File push",
              "1106": "File transfer", "112f": "Phonebook", "1132": "Messages", "1200": "Device ID",
              "fe9f": "Google services", "fe2c": "Google Fast Pair", "fd6f": "Exposure notification",
              "feaa": "Eddystone beacon", "fd44": "Apple Find My", "feed": "Tile", "feec": "Tile",
              "fd84": "Tile", "fd5a": "Samsung SmartTag", "fe33": "Chipolo", "fe07": "Sonos", "fd82": "Sony",
              "fe03": "Amazon", "fdf0": "Google", "fef3": "Google", "fe8f": "CSR", "fe59": "Nordic DFU", "fcf1": "Google Find Hub network", "feb9": "LG", "1101": "Serial port",
              "1801": "Generic attribute"}


def bt_distance(rssi, txp):
    """Rough distance in feet from signal strength (log-distance model). Returns (best, low, high)."""
    p1 = (txp - 41) if isinstance(txp, int) and -40 <= txp <= 20 else -59   # expected dBm at 1 m
    m = lambda n: 10 ** ((p1 - rssi) / (10 * n))
    ft = 3.281
    return round(m(2.6) * ft, 1), round(m(3.3) * ft, 1), round(m(2.0) * ft, 1)


def bt_smooth(hist, now, win=5.0):
    """Median signal over the last few seconds (one reading jumps around a lot)."""
    xs = sorted(r for t, r in hist if now - t <= win) or [hist[-1][1]]
    return xs[len(xs) // 2]


def bt_trend(hist, now):
    """Signal change: recent 4 s against the 4-12 s before. >0 = getting stronger (closer)."""
    new = [r for t, r in hist if now - t <= 4]
    old = [r for t, r in hist if 4 < now - t <= 12]
    if len(new) < 2 or len(old) < 2:
        return 0.0
    return round(sum(new) / len(new) - sum(old) / len(old), 1)


def classify_defense(name, uuids, makers):
    """Returns (category, label, confidence) or (None, None, None). category: tracker/camera."""
    n = name.lower()
    for w, (label, conf) in TRACKER_WORDS.items():
        if w in n:
            return ("tracker", label, conf)
    for w in CAMERA_WORDS:
        if w in n:
            return ("camera", name or "surveillance device", "high")
    for u in uuids:
        if u in TRACKER_UUID:
            label, conf = TRACKER_UUID[u]
            return ("tracker", label, conf)
    return (None, None, None)


def classify_bt(v):
    g = lambda k: (v.get(k) or {}).get("data")
    name = (g("Name") or g("Alias") or "").lower()
    icon = g("Icon") or ""
    mfr = [int(k) for k in (g("ManufacturerData") or {}).keys()]
    if any(w in name for w in FIXED_WORDS) or icon.startswith(("printer", "video", "audio-card")):
        return "fixed", None
    if icon == "phone" or any(w in name for w in PHONE_WORDS):
        return "phone", next((PHONE_MFR[m] for m in mfr if m in PHONE_MFR), "")
    if icon.startswith(("audio-head", "watch")) or any(w in name for w in WEAR_WORDS):
        return "wearable", next((PHONE_MFR.get(m) or WEAR_MFR.get(m) for m in mfr if m in PHONE_MFR or m in WEAR_MFR), "")
    for m in mfr:
        if m in PHONE_MFR:
            return "phone", PHONE_MFR[m]
        if m in WEAR_MFR:
            return "wearable", WEAR_MFR[m]
    return "other", None


SIG_RE = re.compile(r"^\s*signal:\s*(-?\d+)(?:\s*\[([^\]]*)\])?", re.M)
ACK_RE = re.compile(r"last ack signal:\s*(-?\d+)")


def read_signal(iface):
    """Returns [antA, antB, combined, ack] in dBm, or None if not linked."""
    try:
        out = subprocess.run(["iw", "dev", iface, "station", "dump"],
                             capture_output=True, text=True, timeout=1).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    m = SIG_RE.search(out)
    if not m:
        return None
    sig = int(m.group(1))
    chains = [int(x) for x in (m.group(2) or "").replace(" ", "").split(",") if x]
    while len(chains) < 2:
        chains.append(sig)
    a = ACK_RE.search(out)
    ack = int(a.group(1)) if a else sig
    return [chains[0], chains[1], sig, ack]


# ---------------------------------------------------------------- CPU power
# Through steamos-manager (the service Steam's own performance menu uses): no password needed.
SOM = ["busctl", "--user", "--", "com.steampowered.SteamOSManager1", "/com/steampowered/SteamOSManager1"]
SOM_IF = "com.steampowered.SteamOSManager1."
PROFILES = ("low-power", "balanced", "performance", "custom")


def _som(args, timeout=4):
    try:
        r = subprocess.run(["busctl", "--user"] + args, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _som_get(iface, prop):
    out = _som(["get-property", "com.steampowered.SteamOSManager1", "/com/steampowered/SteamOSManager1",
                SOM_IF + iface, prop])
    if not out:
        return None
    val = out.split(" ", 1)[1] if " " in out else ""
    return val.strip('"')


def _som_set(iface, prop, sig, value):
    return _som(["set-property", "com.steampowered.SteamOSManager1", "/com/steampowered/SteamOSManager1",
                 SOM_IF + iface, prop, sig, str(value)]) is not None


def _read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def cpu_temp():
    import glob
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            with open(d + "/name") as f:
                if f.read().strip() == "k10temp":
                    t = _read_int(d + "/temp1_input")
                    return round(t / 1000) if t else None
        except OSError:
            pass
    return None


def cpu_mhz():
    import glob
    vals = [_read_int(p) for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")]
    vals = [v for v in vals if v]
    return round(sum(vals) / len(vals) / 1000) if vals else None


def power_state():
    prof = _som_get("PerformanceProfile1", "PerformanceProfile")
    st = {"ok": prof is not None, "profile": prof, "tdp": None, "tdp_min": 5, "tdp_max": 40,
          "boost": None, "temp": cpu_temp(), "mhz": cpu_mhz()}
    if prof == "custom":    # the TDP limit only exists in the custom profile
        t = _som_get("TdpLimit1", "TdpLimit")
        st["tdp"] = int(t) if t and t.isdigit() else None
        for k, prop in (("tdp_min", "TdpLimitMin"), ("tdp_max", "TdpLimitMax")):
            v = _som_get("TdpLimit1", prop)
            if v and v.isdigit():
                st[k] = int(v)
    b = _som_get("CpuBoost1", "CpuBoostState")
    st["boost"] = None if b is None else b == "1"
    return st


def game_running():
    """True while Steam is running a game (Steam starts every game through 'reaper SteamLaunch').
    Bluetooth scans share the Wi-Fi/Bluetooth radio, so they are paused for online games and BT controllers."""
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as f:
                        if b"SteamLaunch\0AppId=" in f.read(300):
                            return True
                except OSError:
                    pass
    except OSError:
        pass
    return False


class Sensor:
    def __init__(self):
        self.lock = threading.Lock()
        self.iface = wifi_iface()
        self.gw = gateway(self.iface) if self.iface else None
        self.sens = "med"
        self.windows = [deque(maxlen=WINDOW) for _ in LANES]
        self.history = deque(maxlen=HISTORY_SECONDS * SAMPLE_HZ)
        self.waterfall = deque(maxlen=HISTORY_SECONDS * SAMPLE_HZ)
        self.replies = deque()
        self.ema = 0.0
        self.linked = False
        self.last_feats = None
        self.last_motion = 0.0
        self.events = 0
        self.cfg = load_settings()
        self.fb_blocked = False
        self.alert_due = None
        self.last_alert = 0.0
        self.alert_status = ""
        self.log = deque(maxlen=100)            # detection / timer history for the page
        self.log_due = None
        self.alert_pending = False
        self.timer_end = None                   # epoch seconds
        self.timer_len = 0
        self.alarm_at = None                    # epoch seconds
        self.ringing = None                     # "timer" / "alarm" while ringing
        self.raw = [deque(maxlen=3) for _ in LANES]   # for median-of-3 spike filter
        self.above = 0
        self.side = 0.0                                  # -1 = antenna A side, +1 = antenna B side
        self.shadow = 0.0                                # >0: signal blocked (person on the router side)
        self.ema_hist = deque(maxlen=SAMPLE_HZ * 3)
        self.bt = {"ok": False, "people": 0, "low": 0, "high": 0, "phones": 0, "wearables": 0,
                   "other": 0, "list": [], "age": None}
        self.bt_proc = None
        self.bt_seen = {}                       # addr -> tracked device record (for defense)
        self.bt_all = {}            # every device heard recently, for the Bluetooth table
        self.flood_hits = deque(maxlen=6)       # recent BLE-flood scan counts
        self.defense = {"ok": False, "trackers": [], "cameras": [], "following": [],
                        "new_count": 0, "wifi_jam": "ok", "ble_flood": False, "note": ""}
        self.beacon_prev = None
        self.beacon_hist = deque(maxlen=8)
        self.def_alerted = {}                   # alert-key -> last epoch sent (dedupe)
        self.cam = {"ok": False, "people": 0, "conf": 0.0, "ms": 0, "err": "starting camera...", "t": None, "boxes": []}
        self.cam_votes = deque(maxlen=CAM_VOTES)
        self.cam_proc = None
        self.cam_pause_until = 0.0       # time.time() until which camera detection is paused (frees the CPU)
        self.last_wifi = -1e9                   # monotonic time WiFi motion last tripped
        self.recalibrate()

    # --- calibration -----------------------------------------------------
    def recalibrate(self):
        with self.lock:
            self.cal_start = time.monotonic()
            self.cal_scores = []
            self.cal_means = None
            self.cal_vals = [[] for _ in LANES]       # raw dBm per lane while learning
            self.cal_stds = [[] for _ in LANES]       # 1 s wobble per lane while learning
            self.noise = [0.3] * len(LANES)
            self.calibrating = True
            self.floor = 0.0
            self.spread = 0.0
            self.threshold = None
            self.presence = False
            self.history.clear()

    def _finish_cal(self):
        s = sorted(self.cal_scores) or [0.0]
        self.floor = statistics.median(s)
        mad = statistics.median([abs(x - self.floor) for x in s])
        self.spread = max(mad * 1.4826, 0.05)
        self.p95 = s[min(len(s) - 1, int(0.95 * len(s)))]
        self.cal_means = [statistics.median(v) if v else 0 for v in self.cal_vals]
        self.noise = [max(statistics.median(v), 0.15) if v else 0.3 for v in self.cal_stds]
        self.calibrating = False
        self._set_threshold()

    def _set_threshold(self):
        k = SENS[self.sens]
        self.threshold = max(self.floor + max(k * self.spread, 0.15 * self.floor, 0.4),
                             self.p95 * P95_MUL[self.sens], 0.6)

    def set_sens(self, level):
        if level in SENS:
            with self.lock:
                self.sens = level
                if not self.calibrating:
                    self._set_threshold()

    # --- threads ---------------------------------------------------------
    def ping_loop(self):
        seq = 0
        sock = None
        while True:
            if not self.gw:
                time.sleep(1)
                self.iface = self.iface or wifi_iface()
                self.gw = gateway(self.iface) if self.iface else None
                continue
            if sock is None:
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                                         socket.IPPROTO_ICMP)
                    sock.setblocking(False)
                except OSError:
                    time.sleep(2)
                    continue
            seq = (seq + 1) & 0xFFFF
            pkt = b"\x08\x00\x00\x00\x00\x01" + seq.to_bytes(2, "big") + b"HS" * 16
            try:
                sock.sendto(pkt, (self.gw, 0))
            except OSError:
                pass
            now = time.monotonic()
            try:
                while True:
                    sock.recv(512)
                    self.replies.append(now)
            except (BlockingIOError, OSError):
                pass
            while self.replies and now - self.replies[0] > 1.0:
                self.replies.popleft()
            time.sleep(1.0 / PING_HZ)

    def sample_loop(self):
        period = 1.0 / SAMPLE_HZ
        while True:
            t0 = time.monotonic()
            feats = read_signal(self.iface) if self.iface else None
            with self.lock:
                if feats is None:
                    self.linked = False
                else:
                    self.linked = True
                    self.last_feats = feats
                    # median-of-3 removes one-packet spikes without hiding real motion
                    for r, w, v in zip(self.raw, self.windows, feats):
                        r.append(v)
                        w.append(sorted(r)[len(r) // 2])
                    if len(self.windows[0]) >= WINDOW // 2:
                        stds = [statistics.pstdev(w) for w in self.windows]
                        self.ema = 0.35 * sum(stds) + 0.65 * self.ema
                        if self.calibrating:
                            for i, v in enumerate(feats):
                                self.cal_vals[i].append(v)
                                self.cal_stds[i].append(stds[i])
                        elif self.ema > self.floor + 0.5 * (self.threshold - self.floor):
                            self._direction(stds)
                    self._update(t0, feats)
            time.sleep(max(0.0, period - (time.monotonic() - t0)))

    def _direction(self, stds):
        # Left/right: which antenna is disturbed more, each scaled by its own
        # empty-room noise so a naturally jumpy antenna doesn't win every time.
        exA = max(0.0, stds[0] - self.noise[0]) / self.noise[0]
        exB = max(0.0, stds[1] - self.noise[1]) / self.noise[1]
        var_side = (exB - exA) / (exA + exB) if exA + exB > 0.2 else 0.0
        means = [statistics.fmean(list(w)[-SAMPLE_HZ // 2:]) for w in self.windows]
        drops = [b - m for b, m in zip(self.cal_means, means)]      # + = weaker than empty room
        dA, dB = drops[0], drops[1]
        drop_side = (dB - dA) / (abs(dA) + abs(dB) + 0.5)
        self.side = 0.2 * (0.6 * var_side + 0.4 * drop_side) + 0.8 * self.side
        # Front/back: a body between you and the router blocks the signal
        # (level drops); someone on the far side mostly adds wobble.
        block = statistics.fmean(drops[:3])
        self.shadow = 0.15 * max(-1.0, min(1.0, (block - 0.8) / 1.5)) + 0.85 * self.shadow

    # --- ESP32-CAM -----------------------------------------------------
    def cam_loop(self):
        """Keeps camsense.py running and reads its per-frame people counts."""
        while True:
            if time.time() < self.cam_pause_until:
                with self.lock:
                    self.cam.update(ok=False, people=0, boxes=[], poses=[], err="camera paused")
                    self.cam_votes.clear()
                time.sleep(1)
                continue
            url = self.cfg.get("camera") or ""
            if not url or not (os.path.exists(CAM_PY) and os.path.exists(CAM_SCRIPT)):
                with self.lock:
                    self.cam.update(ok=False, err="no camera set up" if not url else "camera helper not installed")
                time.sleep(10)
                continue
            try:
                self.cam_proc = subprocess.Popen([CAM_PY, CAM_SCRIPT, url, str(int(self.cfg.get("camera_vflip", 0))),
                                                  str(int(self.cfg.get("camera_hmirror", 0))),
                                                  str(int(self.cfg.get("camera_led", 0)))], stdin=subprocess.PIPE,
                                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                 text=True, bufsize=1)
            except OSError:
                time.sleep(10)
                continue
            threading.Thread(target=self._cam_pace, args=(self.cam_proc,), daemon=True).start()
            for line in self.cam_proc.stdout:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                with self.lock:
                    if r.get("ok"):
                        self.cam_votes.append(r["people"])
                        self.cam.update(ok=True, people=r["people"], conf=r["conf"], ms=r["ms"],
                                        boxes=r.get("boxes", []), poses=r.get("poses", []), err="",
                                        t=time.monotonic())
                        if r.get("falls"):
                            self.cam["fall_t"] = time.time()
                            self.log.append({"t": time.time(), "kind": "fall",
                                             "text": "⚠ Possible FALL seen on camera: someone went down fast and stayed down"})
                            threading.Thread(target=self._fall_alert, daemon=True).start()
                    else:
                        self.cam_votes.clear()
                        self.cam.update(ok=False, boxes=[], err=r.get("err", "camera error"))
            with self.lock:
                self.cam.update(ok=False, err="camera helper stopped, restarting...")
                self.cam_votes.clear()
            time.sleep(5)

    def _cam_pace(self, proc):
        """Fast frames while the window is open, slow ones in the background."""
        last = None
        while proc.poll() is None:
            if time.time() < self.cam_pause_until:
                proc.terminate()                  # paused: stop detection now, cam_loop waits it out
                return
            want = "fast" if time.monotonic() - LAST_CLIENT[0] < 30 else "slow"
            if want != last:
                try:
                    proc.stdin.write(want + "\n"); proc.stdin.flush()
                    last = want
                except (OSError, ValueError):
                    return
            time.sleep(1)

    def set_led(self, level):
        """Camera light 0-255: saved, and passed to camsense, which also re-sends it after a camera restart."""
        level = max(0, min(255, level))
        self.cfg["camera_led"] = level
        save_settings(self.cfg)
        proc = getattr(self, "cam_proc", None)
        if proc and proc.poll() is None:
            try:
                proc.stdin.write(f"led {level}\n"); proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def _cam_live(self, now):
        return self.cam["ok"] and self.cam["t"] is not None and now - self.cam["t"] < CAM_STALE

    def _cam_person(self, now):
        """True when a person showed up in at least CAM_NEED of the last CAM_VOTES frames."""
        return self._cam_live(now) and sum(1 for n in self.cam_votes if n > 0) >= CAM_NEED

    def _cam_count(self):
        v = sorted(self.cam_votes)
        return v[len(v) // 2] if v else 0

    def _update(self, now, feats):
        if self.calibrating:
            self.cal_scores.append(self.ema)
            if now - self.cal_start >= CAL_SECONDS:
                self._finish_cal()
        else:
            self.above = self.above + 1 if self.ema > self.threshold else 0
            # A person on camera counts even when they sit still (WiFi only sees movement).
            if self.above >= DEBOUNCE:
                self.last_wifi = now
            if self.above >= DEBOUNCE or self._cam_person(now):
                if not self.presence:
                    self.events += 1
                    self.log_due = now + ALERT_DELAY
                    self.alert_pending = self.cfg["alert"] and now - self.last_alert > ALERT_COOLDOWN
                self.presence = True
                self.last_motion = now
            elif self.presence and now - self.last_motion > HOLD_SECONDS:
                self.presence = False
            elif (not self.presence and self.ema < self.threshold * 0.8
                  and now - max(self.last_motion, self.cal_start + CAL_SECONDS) > ADAPT_AFTER):
                # quiet for a while: let the empty-room picture follow slow drift
                # (doors, router changing channel, battery/temperature)
                a = 0.0005   # ~80 s time constant: follows slow drift, not people
                self.floor += a * (self.ema - self.floor)
                self.cal_means = [m + a * (statistics.fmean(w) - m) for m, w in zip(self.cal_means, self.windows)]
                self._set_threshold()
        self.history.append(round(self.ema, 3))
        self.ema_hist.append(self.ema)
        if self.shadow > 0.15:
            self.fb_blocked = True
        elif self.shadow < -0.05:
            self.fb_blocked = False
        if self.log_due and now >= self.log_due:
            self.log_due = None
            text = self.presence_text(now)
            self.log.append({"t": time.time(), "kind": "motion", "text": "Someone " + text})
            if self.alert_pending:
                self.alert_pending = False
                self.last_alert = now
                msg = "Human Sense Super: someone " + text + time.strftime(" (%-I:%M %p)")
                threading.Thread(target=self._send_alert, args=(msg,), daemon=True).start()
        base = self.cal_means or feats
        self.waterfall.append([round(v - b, 1) for v, b in zip(feats, base)])

    def direction_text(self):
        thr = self.threshold or 1.0
        side = -self.side if self.cfg["swap"] else self.side
        lr = "LEFT" if side < -0.15 else "RIGHT" if side > 0.15 else ""
        eh, n = list(self.ema_hist), SAMPLE_HZ
        trend = statistics.fmean(eh[-n:]) - statistics.fmean(eh[-2 * n:-n]) if len(eh) >= 2 * n else 0.0
        mv = "APPROACHING" if trend > 0.12 * thr else "LEAVING" if trend < -0.12 * thr else "MOVING"
        front = self.fb_blocked if self.cfg["router"] == "front" else not self.fb_blocked
        where = "in FRONT of you" if front else "BEHIND you"
        return f"{mv} {where}" + (f", on your {lr}" if lr else "")

    def presence_text(self, now):
        """What to log / send: says whether the camera confirmed it."""
        wifi = now - self.last_wifi < ALERT_DELAY + HOLD_SECONDS
        n = self._cam_count()
        if self._cam_person(now):
            many = f" ({n} people)" if n > 1 else ""
            return (self.direction_text() + ", seen on camera" if wifi else "in view of the camera") + many
        if self._cam_live(now):
            return self.direction_text() + " (WiFi only, not on camera)"
        return self.direction_text()

    def _send_alert(self, msg):
        names = kdeconnect_ping(msg)
        with self.lock:
            self.alert_status = ("sent " + time.strftime("%-I:%M %p") + " to " + ", ".join(names)) if names \
                else "phone not reachable (KDE Connect)"

    def set_cfg(self, key, value):
        with self.lock:
            if key == "alert":
                self.cfg["alert"] = value == "on"
            elif key == "router" and value in ("front", "behind"):
                self.cfg["router"] = value
            elif key == "swap":
                self.cfg["swap"] = value == "1"
            elif key == "hud":
                self.cfg["hud"] = value == "on"
            elif key == "theme" and value in ("dragon", "neon"):
                self.cfg["theme"] = value
            elif key == "background":
                self.cfg["background"] = value == "on"
                threading.Thread(target=set_autostart, args=(value == "on",), daemon=True).start()
            else:
                return
            save_settings(self.cfg)
        if key == "alert" and value == "on":
            threading.Thread(target=self._send_alert,
                             args=("Human Sense Super: phone alerts are ON. You'll get a ping when someone moves.",),
                             daemon=True).start()

    # --- timer / alarm ---------------------------------------------------
    def clock_loop(self):
        while True:
            time.sleep(0.5)
            fire = None
            with self.lock:
                t = time.time()
                if self.timer_end and t >= self.timer_end:
                    mins = self.timer_len / 60
                    fire = ("timer", f"Your {mins:g}-minute timer is done.")
                    self.timer_end = None
                elif self.alarm_at and t >= self.alarm_at:
                    fire = ("alarm", "Alarm: it's " + time.strftime("%-I:%M %p") + ".")
                    self.alarm_at = None
                if fire:
                    self.ringing = fire[0]
                    self.log.append({"t": t, "kind": fire[0], "text": fire[1]})
            if fire:
                threading.Thread(target=self._ring, args=fire, daemon=True).start()

    def _fall_alert(self):
        text = "Someone went down fast and went down and stayed down. Check on them."
        try:
            subprocess.run(["notify-send", "-u", "critical", "-a", "Human Sense Super", "⚠ Possible fall", text], timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        threading.Thread(target=kdeconnect_ping, args=("Human Sense Super ⚠ POSSIBLE FALL: " + text,), daemon=True).start()
        for _ in range(3):
            try:
                subprocess.run(["pw-play", "/usr/share/sounds/ocean/stereo/alarm-clock-elapsed.oga"], timeout=15)
            except (OSError, subprocess.SubprocessError):
                break

    def _ring(self, kind, text):
        try:
            subprocess.run(["notify-send", "-u", "critical", "-a", "Human Sense Super", "⏰ " + kind.title(), text], timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        threading.Thread(target=kdeconnect_ping, args=("Human Sense Super ⏰ " + text,), daemon=True).start()
        for _ in range(6):
            if self.ringing != kind:
                break
            try:
                subprocess.run(["pw-play", "/usr/share/sounds/ocean/stereo/alarm-clock-elapsed.oga"], timeout=15)
            except (OSError, subprocess.SubprocessError):
                time.sleep(2)
        with self.lock:
            if self.ringing == kind:
                self.ringing = None

    def command(self, parts):
        """POST /timer/start/<secs>, /timer/cancel, /alarm/set/<epoch>, /alarm/cancel, /ring/stop"""
        with self.lock:
            what, act = parts[1], parts[2] if len(parts) > 2 else ""
            arg = parts[3] if len(parts) > 3 else ""
            if what == "timer" and act == "start" and arg.isdigit() and 0 < int(arg) <= 24 * 3600:
                self.timer_len = int(arg)
                self.timer_end = time.time() + int(arg)
            elif what == "timer" and act == "cancel":
                self.timer_end = None
            elif what == "alarm" and act == "set" and arg.isdigit():
                self.alarm_at = int(arg)
            elif what == "alarm" and act == "cancel":
                self.alarm_at = None
            elif what == "ring" and act == "stop":
                self.ringing = None

    def bt_loop(self):
        while True:
            if time.monotonic() - LAST_CLIENT[0] > 60 or game_running():
                # nobody is looking at the people count: don't scan, so Bluetooth
                # controllers and headsets aren't disturbed in games
                if self.bt_proc and self.bt_proc.poll() is None:
                    self.bt_stop()
                    self.bt_proc = None
                time.sleep(5)
                continue
            try:
                if self.bt_proc is None or self.bt_proc.poll() is not None:
                    self.bt_proc = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
                    time.sleep(1)
                self.bt_proc.stdin.write("scan on\n"); self.bt_proc.stdin.flush()
                for _ in range(BT_SCAN_ON):
                    time.sleep(1)
                    self._bt_poll()
                while time.monotonic() < BT_FIND["until"] and not game_running():
                    time.sleep(0.5)        # finder open: no pause, fresh readings twice a second
                    self._bt_poll()
                self.bt_proc.stdin.write("scan off\n"); self.bt_proc.stdin.flush()
            except (OSError, ValueError):
                self.bt_proc = None
            for _ in range(BT_SCAN_OFF * 2):        # pause between scans, cut short if a finder opens
                if time.monotonic() < BT_FIND["until"]:
                    break
                time.sleep(0.5)

    def bt_stop(self):
        try:
            self.bt_proc.stdin.write("scan off\nquit\n"); self.bt_proc.stdin.flush()
            self.bt_proc.wait(timeout=2)
        except Exception:
            pass

    def _bt_poll(self):
        try:
            out = subprocess.run(["busctl", "--json=short", "call", "org.bluez", "/",
                                  "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                                 capture_output=True, text=True, timeout=3).stdout
            objs = json.loads(out)["data"][0]
        except Exception:
            return
        seen = {"phone": [], "wearable": [], "other": []}
        now = time.monotonic()
        fresh = 0
        for addr, v in objs.items():
            d = v.get("org.bluez.Device1")
            if not d:
                continue
            rssi = (d.get("RSSI") or {}).get("data")
            if rssi is not None:
                self._bt_table(addr, d, rssi, now)
            if rssi is None or rssi < BT_MIN_RSSI or (d.get("Paired") or {}).get("data"):
                continue
            name = (d.get("Name") or {}).get("data") or (d.get("Alias") or {}).get("data") or ""
            uuids = [u[4:8].lower() for u in ((d.get("UUIDs") or {}).get("data") or [])]
            makers = list(((d.get("ManufacturerData") or {}).get("data") or {}).keys())
            kind, maker = classify_bt(d)
            if kind in seen:
                seen[kind].append({"kind": kind, "maker": maker or "", "rssi": rssi, "id": addr[-8:], "name": name})
            cat, label, conf = classify_defense(name, uuids, makers)
            rec = self.bt_seen.get(addr)
            if rec is None:
                rec = {"first": now, "count": 0, "addr": addr}
                fresh += 1
            rec.update({"last": now, "rssi": rssi, "name": name, "cat": cat,
                        "label": label, "conf": conf})
            rec["count"] += 1
            self.bt_seen[addr] = rec
        # prune devices not seen for a while
        for a in [a for a, r in self.bt_seen.items() if now - r["last"] > 90]:
            del self.bt_seen[a]
        with self.lock:
            for a in [a for a, r in self.bt_all.items() if now - r["last"] > 120]:
                del self.bt_all[a]
        self.flood_hits.append(fresh)
        self._compute_defense(now)
        p, w, o = len(seen["phone"]), len(seen["wearable"]), len(seen["other"])
        # Most people carry one phone, some also a watch or earbuds.
        low = p if p else (1 if w else 0)
        high = p + w + (o // 3)
        guess = max(low, round(p + w * 0.35 + o * 0.15))
        items = sorted(seen["phone"] + seen["wearable"] + seen["other"], key=lambda x: -x["rssi"])[:8]
        with self.lock:
            self.bt = {"ok": True, "people": guess, "low": low, "high": max(high, guess),
                       "phones": p, "wearables": w, "other": o, "list": items, "age": time.monotonic()}

    def _bt_table(self, path, d, rssi, now):
        """Everything known about one device, for the Bluetooth table and finder."""
        g = lambda k: (d.get(k) or {}).get("data")
        addr = g("Address") or path.rsplit("/", 1)[-1][4:].replace("_", ":")
        uuids = [u[4:8].lower() for u in (g("UUIDs") or []) if u.endswith("-0000-1000-8000-00805f9b34fb")]
        mfr = [int(k) for k in (g("ManufacturerData") or {}).keys()]
        kind, maker = classify_bt(d)
        name = g("Name") or ""
        cat, label, conf = classify_defense(name, uuids, [str(m) for m in mfr])
        with self.lock:
            r = self.bt_all.get(addr)
            if r is None:
                r = self.bt_all[addr] = {"first": now, "hist": deque(maxlen=240)}
            if not r["hist"] or r["hist"][-1][0] < now - 0.2:
                r["hist"].append((now, rssi))
            r.update({"last": now, "addr": addr, "name": name, "alias": g("Alias") or "",
                      "kind": kind, "maker": maker or next((MFR_NAMES[m] for m in mfr if m in MFR_NAMES), ""),
                      "icon": g("Icon") or "", "paired": bool(g("Paired")), "connected": bool(g("Connected")),
                      "trusted": bool(g("Trusted")), "txpower": g("TxPower"), "addr_type": g("AddressType") or "",
                      "cls": g("Class"), "appearance": g("Appearance"),
                      "services": [UUID_NAMES.get(u, "Service 0x" + u) for u in uuids],
                      "makers": [MFR_NAMES.get(m, f"Company #{m}") for m in mfr],
                      "tracker": label if cat == "tracker" else None, "camera": cat == "camera"})

    def bt_devices(self, detail_addr=None):
        """Table rows, strongest first. With detail_addr, that device also gets its signal history."""
        now = time.monotonic()
        rows = []
        with self.lock:
            for a, r in self.bt_all.items():
                hist = list(r["hist"])
                if not hist:
                    continue
                sig = bt_smooth(hist, now)
                best, low, high = bt_distance(sig, r["txpower"])
                row = {k: r[k] for k in ("addr", "name", "alias", "kind", "maker", "icon", "paired", "connected",
                                          "trusted", "txpower", "addr_type", "cls", "appearance", "services",
                                          "makers", "tracker", "camera")}
                row.update({"rssi": sig, "raw": hist[-1][1], "ft": best, "ft_lo": low, "ft_hi": high,
                            "trend": bt_trend(hist, now), "seen_s": round(now - r["first"]),
                            "ago_s": round(now - r["last"], 1)})
                if a == detail_addr:
                    row["hist"] = [[round(t - now, 1), v] for t, v in hist if now - t <= 60]
                rows.append(row)
        rows.sort(key=lambda x: -x["rssi"])
        return rows

    def _compute_defense(self, now):
        trackers, cameras, following = [], [], []
        for r in self.bt_seen.values():
            if not r.get("cat"):
                continue
            seen_s = now - r["first"]
            item = {"label": r["label"], "conf": r["conf"], "rssi": r["rssi"],
                    "mins": round(seen_s / 60, 1), "name": r["name"]}
            if r["cat"] == "tracker":
                trackers.append(item)
                # "following" = a tracker seen close, for over 3 minutes
                if seen_s > 180 and r["rssi"] > -80:
                    following.append(item)
            elif r["cat"] == "camera":
                cameras.append(item)
        trackers.sort(key=lambda x: -x["rssi"]); cameras.sort(key=lambda x: -x["rssi"])
        # BLE advertisement flood (e.g. BLE spam): many brand-new devices per scan
        ble_flood = sum(self.flood_hits) >= 40 and max(self.flood_hits or [0]) >= 20
        new_count = sum(1 for r in self.bt_seen.values() if now - r["first"] < 120)
        with self.lock:
            d = self.defense
            d.update({"ok": True, "trackers": trackers[:12], "cameras": cameras[:8],
                      "following": following[:6], "new_count": new_count, "ble_flood": ble_flood})
            d["note"] = ("BLE advertisement flood nearby" if ble_flood else
                         f"{len(trackers)} tracker(s), {len(cameras)} camera(s) seen")
        self._defense_alerts()

    DEF_COOLDOWN = 600.0     # at most one ping per distinct defense alert per 10 min

    def _defense_alerts(self):
        """Ping the phone on NEW serious defense events (tracker following, jam, BLE flood).
        Uses the same PHONE ALERT toggle. Deduped so it doesn't spam."""
        with self.lock:
            if not self.cfg.get("alert"):
                return
            dv = self.defense
            events = []
            for f in dv.get("following", []):
                events.append((f"follow:{f['label']}", f"a {f['label']} has been following you ({f['label']} seen {f['mins']} min nearby)"))
            if dv.get("ble_flood"):
                events.append(("flood", "a Bluetooth advertisement flood nearby (possible spam attack)"))
            if dv.get("wifi_jam") == "jam":
                events.append(("jam", "possible WiFi jamming or deauth flooding nearby"))
            now = time.time()
            to_send = []
            for key, text in events:
                if now - self.def_alerted.get(key, 0) > self.DEF_COOLDOWN:
                    self.def_alerted[key] = now
                    to_send.append(text)
            # forget stale keys so the same thing can re-alert later
            self.def_alerted = {k: v for k, v in self.def_alerted.items() if now - v < self.DEF_COOLDOWN * 3}
        for text in to_send:
            msg = "Human Sense Super \u26a0 Defense: " + text + time.strftime(" (%-I:%M %p)")
            threading.Thread(target=self._send_defense_alert, args=(msg,), daemon=True).start()

    def _send_defense_alert(self, msg):
        names = kdeconnect_ping(msg)
        with self.lock:
            self.alert_status = ("sent " + time.strftime("%-I:%M %p") + " to " + ", ".join(names)) if names \
                else "phone not reachable (KDE Connect)"

    def jam_poll(self):
        """Passively watch WiFi beacon health. A spike while signal is strong can mean
        deauth flooding or jamming nearby. We only read our own link stats; we send nothing."""
        while True:
            time.sleep(2.5)
            missed = None
            try:
                with open("/proc/net/wireless") as f:
                    for line in f:
                        if self.iface and line.strip().startswith(self.iface + ":"):
                            parts = line.replace(".", " ").split()
                            missed = int(parts[-1])
            except (OSError, ValueError, IndexError):
                pass
            if missed is None:
                continue
            with self.lock:
                if self.beacon_prev is not None:
                    self.beacon_hist.append(max(0, missed - self.beacon_prev))
                self.beacon_prev = missed
                recent = sum(self.beacon_hist)
                linked = self.linked
            level = "ok"
            if linked and recent >= 30:
                level = "jam"
            elif linked and recent >= 10:
                level = "warn"
            with self.lock:
                self.defense["wifi_jam"] = level
            self._defense_alerts()

    # --- snapshot for the page ------------------------------------------
    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            if not self.linked:
                state = "NO WIFI"
            elif self.calibrating:
                state = "LEARNING"
            elif len(self.replies) < 3 and not self.presence:
                state = "ROUTER QUIET"
            else:
                state = "PRESENCE" if self.presence else "CLEAR"
            cam_live = self._cam_live(now)
            cam = {"ok": cam_live, "err": self.cam["err"] if not cam_live else "",
                   "people": self._cam_count() if cam_live else 0,
                   "person": self._cam_person(now), "conf": self.cam["conf"], "ms": self.cam["ms"],
                   "boxes": self.cam["boxes"] if cam_live else [],
                   "poses": self.cam.get("poses", []) if cam_live else [],
                   "fall_t": self.cam.get("fall_t"),
                   "paused": max(0, round(self.cam_pause_until - time.time())),
                   "rssi": CAM_LINK.get("rssi") if cam_live else None,
                   "wifi_ch": CAM_LINK.get("wifi_ch"),
                   "wifi": now - self.last_wifi < HOLD_SECONDS}
            hist = list(self.history)
            eh, n = list(self.ema_hist), SAMPLE_HZ
            trend = statistics.fmean(eh[-n:]) - statistics.fmean(eh[-2 * n:-n]) if len(eh) >= 2 * n else 0.0
            closeness = 0.0
            if self.threshold:
                span = max(self.threshold * 2.2 - self.floor, 0.1)
                closeness = min(1.0, max(0.0, (self.ema - self.floor) / span))
            bt = dict(self.bt)
            bt["age"] = round(now - bt["age"]) if bt["age"] else None
            return {
                "cam": cam,
                "bt": bt,
                "signal_dbm": self.last_feats[2] if self.last_feats else None,
                "ver": VERSION,
                "cfg": dict(self.cfg),
                "glasses": dict(GLASSES),
                "log": list(self.log)[-50:],
                "timer_end": self.timer_end,
                "timer_len": self.timer_len,
                "alarm_at": self.alarm_at,
                "ringing": self.ringing,
                "bt_list": self.bt.get("list", []),
                "defense": dict(self.defense),
                "alert_status": self.alert_status,
                "power": dict(POWER),
                "cam_led": int(self.cfg.get("camera_led", 0)),
                "side": round(self.side, 3),
                "shadow": round(self.shadow, 3),
                "trend": round(trend, 3),
                "closeness": round(closeness, 3),
                "state": state,
                "presence": self.presence and state == "PRESENCE",
                "cal_left": max(0, CAL_SECONDS - (now - self.cal_start)) if self.calibrating else 0,
                "cal_total": CAL_SECONDS,
                "now": round(self.ema, 2),
                "floor": round(self.floor, 2),
                "peak": round(max(hist), 2) if hist else 0,
                "threshold": round(self.threshold, 2) if self.threshold else None,
                "margin": round(self.threshold - self.ema, 2) if self.threshold else None,
                "signal": self.last_feats,
                "replies": len(self.replies),
                "iface": self.iface,
                "sens": self.sens,
                "events": self.events,
                "history": hist,
                "waterfall": list(self.waterfall)[-120:],
                "lanes": LANES,
                "hz": SAMPLE_HZ,
            }


SENSOR = None
POWER = {"ok": False}
POWER_GEN = [0]      # bumps on every change, so a reading taken before it is thrown away


def power_loop():
    while True:
        try:
            g = POWER_GEN[0]
            st = power_state()
            if g == POWER_GEN[0]:
                POWER.update(st)
        except Exception:
            pass
        time.sleep(3)


def power_set(kind, value):
    """kind: profile | tdp | boost. Returns True when steamos-manager took it."""
    ok = False
    if kind == "profile" and value in PROFILES:
        ok = _som_set("PerformanceProfile1", "PerformanceProfile", "s", value)
    elif kind == "tdp" and value.isdigit():
        if _som_get("PerformanceProfile1", "PerformanceProfile") != "custom":
            _som_set("PerformanceProfile1", "PerformanceProfile", "s", "custom")
            time.sleep(0.5)
        w = max(POWER.get("tdp_min") or 5, min(POWER.get("tdp_max") or 40, int(value)))
        ok = _som_set("TdpLimit1", "TdpLimit", "u", w)
    elif kind == "boost" and value in ("0", "1"):
        ok = _som_set("CpuBoost1", "CpuBoostState", "u", value)
    POWER_GEN[0] += 1
    if ok:   # show it at once; steamos-manager reports the new value a moment later
        if kind == "profile":
            POWER.update(profile=value, tdp=POWER.get("tdp") if value == "custom" else None)
        elif kind == "tdp":
            POWER.update(profile="custom", tdp=w)
        elif kind == "boost":
            POWER.update(boost=value == "1")

    def confirm(g):
        time.sleep(1.2)
        try:
            st = power_state()
            if g == POWER_GEN[0]:
                POWER.update(st)
        except Exception:
            pass
    threading.Thread(target=confirm, args=(POWER_GEN[0],), daemon=True).start()
    return ok
LAST_CLIENT = [time.monotonic()]
CAM_LINK = {}    # camera Wi-Fi signal (dBm), from its /status page


def cam_link_loop():
    """Read the camera's signal strength: every 5 s while the window is open, every 60 s otherwise."""
    while True:
        try:
            url = live_url()
            if url:
                base = url.rsplit(":", 1)[0]
                with urllib.request.urlopen(base + "/status", timeout=5) as r:
                    d = json.load(r)
                if "rssi" in d:
                    CAM_LINK.update(rssi=int(d["rssi"]), wifi_ch=d.get("wifi_ch"))
        except Exception:
            CAM_LINK.pop("rssi", None)
        time.sleep(5 if time.monotonic() - LAST_CLIENT[0] < 30 else 60)


LIVE_LOCK = threading.Lock()     # the ESP32 serves one video stream at a time


def live_url():
    """The camera's video stream (port 81), with a .local name looked up over IPv4 only
    (a normal lookup waits ~5 s for an IPv6 answer that never comes)."""
    parts = urllib.parse.urlsplit(SENSOR.cfg.get("camera") or "")
    host = parts.hostname or ""
    if not host:
        return None
    if host.endswith(".local"):
        host = socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    return f"http://{host}:81/stream"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        LAST_CLIENT[0] = time.monotonic()
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        self.path = self.path.split("?")[0]
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/whobee.svg":
            try:
                with open(WHOBEE_ICON, "rb") as f:
                    self._send(200, f.read(), "image/svg+xml")
            except OSError:
                self._send(404, b"no whobee", "text/plain")
        elif self.path in ("/hud", "/hud.html"):
            with open(os.path.join(HERE, "hud.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/hud/info":
            self._send(200, json.dumps({"battery": battery_pct(), "show": GLASSES["hud"],
                                        "theme": SENSOR.cfg.get("theme", "neon")}).encode(), "application/json")
        elif self.path == "/icon.svg":
            with open(os.path.join(HERE, "icon.svg"), "rb") as f:
                self._send(200, f.read(), "image/svg+xml")
        elif self.path == "/cam.jpg":
            try:
                with open(CAM_PREVIEW, "rb") as f:
                    self._send(200, f.read(), "image/jpeg")
            except OSError:
                self._send(404, b"no camera image yet", "text/plain")
        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                hud = "hud" in query
                while True:
                    LAST_CLIENT[0] = time.monotonic()
                    if not hud:
                        LAST_MAIN[0] = time.monotonic()     # the main window is open
                    data = json.dumps(SENSOR.snapshot())
                    self.wfile.write(f"data: {data}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(0.15)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
        elif self.path == "/state":
            # small summary for the desktop widget (no need to keep a stream open)
            d = SENSOR.snapshot()
            cam, bt, dv = d.get("cam") or {}, d.get("bt") or {}, d.get("defense") or {}
            out = {"state": d.get("state"), "presence": d.get("presence"), "events": d.get("events"),
                   "cam_ok": cam.get("ok"), "cam_people": cam.get("people", 0), "cam_conf": cam.get("conf", 0),
                   "bt": bt.get("count", len(d.get("bt_list") or [])),
                   "trackers": len(dv.get("trackers") or []), "cameras": len(dv.get("cameras") or []),
                   "jam": dv.get("jam")}
            self._send(200, json.dumps(out).encode(), "application/json")
        elif self.path == "/bt/all":
            self._send(200, json.dumps({"scanning": not game_running(), "devices": SENSOR.bt_devices()}).encode(),
                       "application/json")
        elif self.path.startswith("/bt/find/"):
            addr = urllib.parse.unquote(self.path[len("/bt/find/"):]).upper()
            BT_FIND.update(addr=addr, until=time.monotonic() + 8)    # page re-asks every second while open
            rows = SENSOR.bt_devices(addr)
            dev = next((r for r in rows if r["addr"] == addr), None)
            self._send(200, json.dumps({"device": dev}).encode(), "application/json")
        elif self.path == "/live":
            self._live()
        else:
            self._send(404, b"not found", "text/plain")

    def _live(self):
        """Pass the camera's live video through to the page."""
        if not LIVE_LOCK.acquire(timeout=3):
            return self._send(503, b"camera video already open elsewhere", "text/plain")
        upstream = None
        try:
            url = live_url()
            if not url:
                return self._send(404, b"no camera set up", "text/plain")
            try:
                upstream = urllib.request.urlopen(url, timeout=6)
            except OSError:
                return self._send(502, b"camera not reachable", "text/plain")
            self.send_response(200)
            self.send_header("Content-Type", upstream.headers.get("Content-Type", "multipart/x-mixed-replace"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while True:
                LAST_CLIENT[0] = time.monotonic()
                chunk = upstream.read1(16384)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if upstream:
                upstream.close()
            LIVE_LOCK.release()

    def do_POST(self):
        LAST_CLIENT[0] = time.monotonic()
        if self.path == "/open/whobee":
            # open the Whobee FPV app (its own window); the launcher starts its receiver if needed
            if os.path.exists(WHOBEE_LAUNCH):
                subprocess.Popen([WHOBEE_LAUNCH], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        elif self.path.startswith("/open/app/"):
            # open a camera app from Waydroid (Android) in its own window; optionally pause our camera
            pkg = {"annke": "com.kean.annkea", "alfred": "com.ivuu"}.get(self.path.rsplit("/", 1)[1])
            if not pkg:
                return self._send(404, b"unknown app", "text/plain")
            subprocess.Popen(["sh", "-c", "waydroid status | grep -q 'Session:.*RUNNING' || "
                              "{ waydroid show-full-ui & sleep 20; }; waydroid app launch " + pkg],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        elif self.path == "/recal":
            SENSOR.recalibrate()
        elif self.path.startswith("/sens/"):
            SENSOR.set_sens(self.path.split("/")[-1])
        elif self.path.split("/")[1] in ("timer", "alarm", "ring"):
            SENSOR.command(self.path.split("/"))
        elif self.path.startswith("/cam/led/") and self.path[9:].isdigit():
            SENSOR.set_led(int(self.path[9:]))
        elif self.path.startswith("/power/"):
            parts = self.path.split("/")      # /power/profile/balanced, /power/tdp/15, /power/boost/0
            if len(parts) == 4:
                power_set(parts[2], parts[3])
        elif self.path.startswith("/cam/pause/"):
            # /cam/pause/<minutes>; 0 resumes
            try:
                mins = max(0.0, min(240.0, float(self.path.rsplit("/", 1)[1])))
            except ValueError:
                return self._send(400, b"bad minutes", "text/plain")
            SENSOR.cam_pause_until = time.time() + mins * 60 if mins else 0.0
        elif self.path.startswith("/cfg/"):
            parts = self.path.split("/")
            if len(parts) == 4:
                SENSOR.set_cfg(parts[2], parts[3])
        else:
            return self._send(404, b"not found", "text/plain")
        self._send(200, b"ok", "text/plain")


# ---------- display glasses (RayNeo etc.): a see-through HUD on the external screen ----------
LAST_MAIN = [0.0]
GLASSES = {"connected": False, "output": None, "hud": False}
# Chrome is a flatpak: it can only use a profile inside its own ~/.var/app folder
HUD_PROFILE = os.path.expanduser("~/.var/app/com.google.Chrome/data/humansense-hud")
HUD_TMP = os.path.expanduser("~/.cache/humansense-hud")
HUD_TITLE = "Human Sense Super HUD"


def battery_pct():
    for b in glob.glob("/sys/class/power_supply/BAT*/capacity"):
        try:
            return int(open(b).read().strip())
        except (OSError, ValueError):
            pass
    return -1


def external_outputs():
    """Connected screens other than the built-in panel, e.g. ['DP-1'] when glasses are plugged in."""
    out = []
    for st in sorted(glob.glob("/sys/class/drm/card*-*/status")):
        conn = os.path.basename(os.path.dirname(st)).split("-", 1)[1]
        if conn.startswith(("eDP", "LVDS", "DSI", "Writeback")):
            continue
        try:
            if open(st).read().strip() == "connected":
                out.append(conn)
        except OSError:
            pass
    return out


def kwin_script(js):
    """Runs a one-off KWin script (window placement on Plasma Wayland)."""
    path = os.path.join(HUD_TMP, "kwin-hud.js")
    os.makedirs(HUD_TMP, exist_ok=True)
    with open(path, "w") as f:
        f.write(js)
    q = ["qdbus", "org.kde.KWin", "/Scripting"]
    try:
        subprocess.run(q + ["org.kde.kwin.Scripting.unloadScript", "humansense_hud"], capture_output=True, timeout=3)
        sid = subprocess.run(q + ["org.kde.kwin.Scripting.loadScript", path, "humansense_hud"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        if sid.lstrip("-").isdigit() and int(sid) >= 0:
            subprocess.run(["qdbus", "org.kde.KWin", f"/Scripting/Script{sid}", "org.kde.kwin.Script.run"],
                           capture_output=True, timeout=3)
            time.sleep(0.5)
        subprocess.run(q + ["org.kde.kwin.Scripting.unloadScript", "humansense_hud"], capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        pass


def hud_place(output):
    """Puts the HUD window full screen on the glasses (or on the only screen if they're mirrored)."""
    kwin_script("""
var want = %s, title = %s, placed = false;
workspace.windowList().forEach(function (w) {
  if (!w.caption || w.caption.indexOf(title) < 0) return;
  var o = null;
  workspace.screens.forEach(function (s) { if (s.name === want) o = s; });
  if (o) workspace.sendClientToScreen(w, o);
  w.fullScreen = true; w.keepAbove = true; w.skipTaskbar = true; w.skipSwitcher = true; w.skipPager = true;
  placed = true;
});
print("HUMANSENSE_HUD placed=" + placed);
""" % (json.dumps(output), json.dumps(HUD_TITLE)))


def hud_close():
    kwin_script("""
workspace.windowList().forEach(function (w) { if (w.caption && w.caption.indexOf(%s) >= 0) w.closeWindow(); });
""" % json.dumps(HUD_TITLE))


def glasses_loop():
    """Shows the HUD on display glasses while the main window is open; removes it when they're unplugged."""
    proc, placed_on = None, None
    while True:
        time.sleep(2)
        outs = external_outputs()
        GLASSES["connected"] = bool(outs)
        GLASSES["output"] = outs[0] if outs else None
        want = bool(outs) and SENSOR.cfg.get("hud", True) and time.monotonic() - LAST_MAIN[0] < 8
        running = proc is not None and proc.poll() is None
        if want and not running:
            theme = SENSOR.cfg.get("theme", "neon")
            url = f"http://127.0.0.1:{PORT}/hud?theme={theme}"
            cmd = ["flatpak", "run", "com.google.Chrome", f"--app={url}", f"--user-data-dir={HUD_PROFILE}",
                   "--no-first-run", "--window-size=1920,1080", "--force-device-scale-factor=1"]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                proc = None
                continue
            GLASSES["hud"] = True
            for _ in range(6):            # the window takes a moment to appear
                time.sleep(1.5)
                hud_place(outs[0])
            placed_on = outs[0]
        elif not want and running:
            GLASSES["hud"] = False
            hud_close()
            time.sleep(1)
            if proc.poll() is None:
                proc.terminate()
            proc = None
        elif want and running and placed_on != outs[0]:
            hud_place(outs[0])
            placed_on = outs[0]
        GLASSES["hud"] = proc is not None and proc.poll() is None


def idle_watchdog(server):
    while True:
        time.sleep(5)
        if not SENSOR.cfg.get("background") and time.monotonic() - LAST_CLIENT[0] > IDLE_EXIT_SECONDS:
            server.shutdown()
            return


def main():
    global SENSOR
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("Human Sense Super is already running.")
        return 0
    server.daemon_threads = True
    SENSOR = Sensor()
    threading.Thread(target=power_loop, daemon=True).start()
    for fn in (SENSOR.ping_loop, SENSOR.sample_loop, SENSOR.bt_loop, SENSOR.clock_loop, SENSOR.jam_poll,
               SENSOR.cam_loop, cam_link_loop, glasses_loop):
        threading.Thread(target=fn, daemon=True).start()
    threading.Thread(target=idle_watchdog, args=(server,), daemon=True).start()
    print(f"Human Sense Super on http://127.0.0.1:{PORT}  (wifi: {SENSOR.iface}, router: {SENSOR.gw}, "
          f"camera: {SENSOR.cfg.get('camera') or 'off'})")
    try:
        server.serve_forever()
    finally:
        SENSOR.bt_stop()
        if SENSOR.cam_proc and SENSOR.cam_proc.poll() is None:
            SENSOR.cam_proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
