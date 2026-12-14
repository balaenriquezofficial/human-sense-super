#!/usr/bin/env python3
"""Human Sense camera helper: counts people in view of the ESP32-CAM.

Started by humansense.py with the app's private Python (.venv), because it
needs OpenCV. It grabs still frames from the camera's /capture page, runs the
YOLOX person detector (OpenCV model zoo, Apache 2.0) and prints one JSON line
per frame on stdout:

    {"ok": true, "people": 1, "conf": 0.91, "boxes": [[x1, y1, x2, y2, score], ...], "ms": 180}
    {"ok": false, "err": "camera not reachable"}

Box coordinates are fractions of the frame (0..1).
Commands on stdin, one per line: "fast" (window open: ~2.5 frames/s and keep a
preview image) or "slow" (background: ~1 frame every 1.5 s). It exits when stdin
closes, so it never outlives the app.

Run by hand for a quick check:  .venv/bin/python camsense.py http://192.168.1.50 [VFLIP HMIRROR]
VFLIP and HMIRROR (0 or 1) set the camera's orientation; flip both to turn the picture 180 degrees.
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "yolox_2022nov.onnx")
PREVIEW = os.path.join(HERE, "cam_latest.jpg")
INPUT = 640
PERSON = 0                 # COCO class 0
MIN_SCORE = 0.62           # person confidence needed to count (bed + clothes scored up to ~0.55)
MIN_HEIGHT = 0.06          # ignore "people" shorter than 6% of the frame (far-away noise)
# Second chance for hard cases (a toddler crawling, someone half-hidden): a weaker detection counts
# when that spot is MOVING and it keeps showing up. Beds and clothes can score ~0.5 but never move.
LOW_SCORE = 0.25
MOTION_MIN = 0.03          # share of the box's pixels that changed since the last frame
HOLD_S = 8.0               # once confirmed, keep counting it through short pauses (sitting still)
FALL_STILL_S = 1.0         # after going down, they must stay down and still this long before the alarm
FRAMESIZE_VGA = 10         # esp32-camera framesize_t: 640x480
INTERVAL = {"fast": 0.7, "slow": 1.5}   # seconds between checks: window open / in the background

mode = ["slow"]


LED = [0]          # camera light level 0-255, set on every (re)connect
LED_DIRTY = [False]


def stdin_reader():
    for line in sys.stdin:
        cmd = line.strip()
        if cmd in INTERVAL:
            mode[0] = cmd
        elif cmd.startswith("led ") and cmd[4:].isdigit():
            LED[0] = max(0, min(255, int(cmd[4:])))
            LED_DIRTY[0] = True
    os._exit(0)            # parent closed the pipe: the app has stopped


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


class PersonDetector:
    """YOLOX-S post-processing, following opencv_zoo's object_detection_yolox/yolox.py."""

    def __init__(self, path):
        self.net = cv2.dnn.readNet(path)
        grids, strides = [], []
        for s in (8, 16, 32):
            n = INPUT // s
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), s))
        self.grids = np.concatenate(grids).astype(np.float32)
        self.strides = np.concatenate(strides).astype(np.float32)

    def detect(self, bgr, min_score=None):
        min_score = MIN_SCORE if min_score is None else min_score
        h, w = bgr.shape[:2]
        r = min(INPUT / h, INPUT / w)
        padded = np.full((INPUT, INPUT, 3), 114, dtype=np.float32)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        padded[: int(h * r), : int(w * r)] = cv2.resize(rgb, (int(w * r), int(h * r)))
        self.net.setInput(padded.transpose(2, 0, 1)[np.newaxis])
        dets = self.net.forward(self.net.getUnconnectedOutLayersNames())[0][0]

        xy = (dets[:, :2] + self.grids) * self.strides
        wh = np.exp(dets[:, 2:4]) * self.strides
        score = dets[:, 4] * dets[:, 5 + PERSON]
        keep = score >= min_score
        xy, wh, score = xy[keep], wh[keep], score[keep]
        if not len(score):
            return []
        boxes = np.concatenate([xy - wh / 2, wh], axis=1) / r          # x, y, w, h in frame pixels
        idx = cv2.dnn.NMSBoxes(boxes.tolist(), score.tolist(), min_score, 0.5)
        people = []
        for i in np.array(idx).flatten():
            x, y, bw, bh = boxes[i]
            if bh / h < MIN_HEIGHT:
                continue
            # plain Python floats: numpy float32 can't be written as JSON
            people.append([float(max(0.0, x / w)), float(max(0.0, y / h)), float(min(1.0, (x + bw) / w)),
                           float(min(1.0, (y + bh) / h)), float(score[i])])
        return sorted(people, key=lambda p: -p[4])


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class SoftPeople:
    """Confirms weaker detections that move and persist; rejects still things like a bed or laundry."""

    def __init__(self):
        self.prev = None                 # small grey copy of the last frame
        self.last_moving = None          # which pixels changed since the last frame (shared with FallWatch)
        self.recent = []                 # weak candidates from the last 2 frames
        self.held = []                   # [box, expires_at] confirmed soft people

    def motion_map(self, frame):
        g = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (160, 120)), cv2.COLOR_BGR2GRAY), (5, 5), 0)
        prev, self.prev = self.prev, g
        if prev is None:
            return None
        diff = cv2.absdiff(g, prev) > 18
        if diff.mean() > 0.45:           # whole picture changed (light switched, camera moved): no info
            return None
        return diff

    def update(self, frame, strong, weak):
        now = time.monotonic()
        moving = self.last_moving = self.motion_map(frame)
        cands = [p for p in weak if p[4] < MIN_SCORE and (p[3] - p[1]) >= MIN_HEIGHT
                 and all(iou(p, q) < 0.4 for q in strong)]
        self.held = [h for h in self.held if h[1] > now]
        out = []
        for p in cands:
            seen_before = sum(any(iou(p, q) > 0.3 for q in fr) for fr in self.recent)
            held = next((h for h in self.held if iou(p, h[0]) > 0.3), None)
            frac = 0.0
            if moving is not None:
                x1, y1, x2, y2 = (int(p[0] * 160), int(p[1] * 120), max(int(p[2] * 160), int(p[0] * 160) + 1),
                                  max(int(p[3] * 120), int(p[1] * 120) + 1))
                frac = float(moving[y1:y2, x1:x2].mean())
            if (frac >= MOTION_MIN and seen_before >= 1) or held:
                if held:
                    self.held.remove(held)
                self.held.append([p[:4], now + HOLD_S if frac >= MOTION_MIN else held[1] if held else now + HOLD_S])
                out.append(p)
        self.recent = (self.recent + [cands])[-2:]
        return out


def posture(p, fw=640, fh=480):
    """standing / sitting / lying from the box shape (in real pixels, not 0-1 units)."""
    if p[1] < 0.05 and p[3] > 0.95:
        return "standing"          # taller than the picture (close to the camera): can't be lying down
    w, h = (p[2] - p[0]) * fw, max(1e-6, (p[3] - p[1]) * fh)
    r = w / h
    return "lying" if r > 1.2 else "standing" if r < 0.65 else "sitting"


class FallWatch:
    """A fall = standing -> lying within 6 s (at most one 'sitting' frame between), dropping lower in the picture, then staying down and
    still for FALL_STILL_S. The 'stays still' part keeps a toddler plopping down to play from setting it off."""

    def __init__(self):
        self.tracks = []        # {"box", "hist": [(t, posture, cy)], "fallen_at", "alerted"}
        self.cool = 0.0

    def update(self, people, now, moving=None):
        new = []
        for p in people:
            # match to the same person as last time: overlap, or failing that (a fall changes the box
            # from tall to wide) the nearest one whose middle is close by
            ctr = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            dist = lambda tr: abs(ctr(p)[0] - ctr(tr["box"])[0]) + abs(ctr(p)[1] - ctr(tr["box"])[1])
            free = [tr for tr in self.tracks if tr not in new and now - tr.get("seen", now) <= 6.0]
            best = max(free, key=lambda tr: iou(p, tr["box"]), default=None)
            if best is None or iou(p, best["box"]) <= 0.2:
                near = min(free, key=dist, default=None)
                best = near if near is not None and dist(near) < 0.35 else None
            tr = best or {"box": p, "hist": [], "fallen_at": None, "alerted": False}
            pose = posture(p)
            cy = (p[1] + p[3]) / 2
            tr["hist"] = [h for h in tr["hist"] if now - h[0] <= 12] + [(now, pose, cy)]
            # just went down?
            if pose == "lying" and tr["fallen_at"] is None:
                was_up = [h for h in tr["hist"][:-1] if now - h[0] <= 6.0 and h[1] == "standing"]
                # a fall passes through "sitting" for at most one frame; lying down on purpose takes longer
                after = [h for h in tr["hist"][:-1] if was_up and h[0] > was_up[-1][0]]
                if was_up and sum(h[1] == "sitting" for h in after) <= 1 and cy - min(h[2] for h in was_up) >= 0.06:
                    tr["fallen_at"], tr["fall_box"] = now, p[:4]
            if pose != "lying":
                tr["fallen_at"], tr["alerted"] = None, False
            tr["box"], tr["seen"] = p, now
            new.append(tr)
        # keep people the detector briefly lost (a missed frame) for 6 s, so their history survives.
        # Someone who just FELL is kept longer: the detector often loses a person lying still, but if
        # nothing moves where they went down, they are still there.
        lost = [tr for tr in self.tracks if tr not in new]
        keep = []
        for tr in lost:
            if tr["fallen_at"] is not None and not tr["alerted"]:
                frac = None
                if moving is not None:
                    b = tr["fall_box"]
                    x1, y1 = int(b[0] * 160), int(b[1] * 120)
                    x2, y2 = max(int(b[2] * 160), x1 + 1), max(int(b[3] * 120), y1 + 1)
                    frac = float(moving[y1:y2, x1:x2].mean())
                if frac is not None and frac > 0.06:
                    tr["fallen_at"] = None                 # movement where they fell: got up / moved off
                elif now - tr.get("seen", now) <= FALL_STILL_S + 10:
                    keep.append(tr)
                    continue
            if now - tr.get("seen", now) <= 6.0:
                keep.append(tr)
        self.tracks = new + keep
        events, poses = [], []
        for tr in new:
            p, pose = tr["box"], tr["hist"][-1][1]
            if tr["fallen_at"] is not None:
                # rolled / crawled away = playing, not hurt. Judged by overlap, so detector jitter on a
                # big close-up box doesn't count as moving
                if iou(p, tr["fall_box"]) < 0.3:
                    tr["fallen_at"] = None
                elif now - tr["fallen_at"] >= FALL_STILL_S and not tr["alerted"] and now > self.cool:
                    tr["alerted"] = True
                    self.cool = now + 60
                    events.append([round(v, 3) for v in p[:4]])
                if tr["fallen_at"] is not None:
                    pose = "fallen"
            poses.append(pose)
        # lost from view but still where they fell, not moving: confirm the fall the same way
        for tr in keep:
            if tr["fallen_at"] is not None and not tr["alerted"] and now - tr["fallen_at"] >= FALL_STILL_S and now > self.cool:
                tr["alerted"] = True
                self.cool = now + 60
                events.append([round(v, 3) for v in tr["fall_box"]])
        return poses, events


def resolve(url):
    """Turn http://esp32cam.local into http://192.168.x.x, asking for IPv4 only.
    A normal lookup of a .local name waits ~5 s for an IPv6 answer that never comes."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if not host.endswith(".local"):
        return url
    ip = socket.getaddrinfo(host, parts.port or 80, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    netloc = ip + (f":{parts.port}" if parts.port else "")
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc)).rstrip("/")


import http.client
JPEG_QUALITY = 14          # 10 = camera default; 14 is ~20% smaller, same detection, less radio time far away
_CONN = {}                 # one kept-open connection per camera host: no new TCP handshake for every photo


def fetch(url, timeout=6):
    """GET over a reused connection to the camera; falls back to a fresh one if the camera dropped it."""
    parts = urllib.parse.urlsplit(url)
    key = (parts.hostname, parts.port or 80)
    path = parts.path + ("?" + parts.query if parts.query else "")
    for attempt in (0, 1):
        conn = _CONN.get(key)
        if conn is None:
            conn = _CONN[key] = http.client.HTTPConnection(key[0], key[1], timeout=timeout)
        try:
            conn.request("GET", path, headers={"Connection": "keep-alive"})
            resp = conn.getresponse()
            data = resp.read()
            if resp.status != 200:
                raise OSError(f"camera answered {resp.status}")
            if (resp.getheader("Connection") or "").lower() == "close":
                conn.close(); _CONN.pop(key, None)
            return data
        except (OSError, http.client.HTTPException):
            conn.close(); _CONN.pop(key, None)
            if attempt:
                raise


def save_preview(frame, people):
    h, w = frame.shape[:2]
    for x1, y1, x2, y2, s in people:
        p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
        cv2.rectangle(frame, p1, p2, (208, 63, 255), 2)
        cv2.putText(frame, f"person {s:.0%}", (p1[0] + 3, max(14, p1[1] - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (208, 63, 255), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if ok:
        tmp = PREVIEW + ".tmp"
        with open(tmp, "wb") as f:
            f.write(buf.tobytes())
        os.replace(tmp, PREVIEW)


def main():
    if len(sys.argv) < 2:
        print("usage: camsense.py http://CAMERA-ADDRESS", file=sys.stderr)
        return 2
    named = sys.argv[1].rstrip("/")
    base = named
    orient = {"vflip": sys.argv[2], "hmirror": sys.argv[3]} if len(sys.argv) >= 4 else {}
    if len(sys.argv) >= 5 and sys.argv[4].isdigit():
        LED[0] = int(sys.argv[4])
    cv2.setNumThreads(2)       # leave the rest of the CPU for games
    detector = PersonDetector(MODEL)
    soft = SoftPeople()
    falls = FallWatch()
    threading.Thread(target=stdin_reader, daemon=True).start()
    configured = False
    while True:
        t0 = time.monotonic()
        try:
            if not configured:
                base = resolve(named)     # look the name up again on every reconnect (address may change)
                # the camera forgets this on every restart, so set it on each (re)connect
                fetch(f"{base}/control?var=framesize&val={FRAMESIZE_VGA}")
                fetch(f"{base}/control?var=quality&val={JPEG_QUALITY}")
                for var, val in orient.items():      # people must be upright for the detector
                    fetch(f"{base}/control?var={var}&val={int(val)}")
                fetch(f"{base}/control?var=led_intensity&val={LED[0]}")
                LED_DIRTY[0] = False
                configured = True
                time.sleep(0.5)
            if LED_DIRTY[0]:
                LED_DIRTY[0] = False
                fetch(f"{base}/control?var=led_intensity&val={LED[0]}")
            data = fetch(f"{base}/capture")
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                raise ValueError("bad image from camera")
            if frame.shape[1] != 640:
                # the camera restarted (it forgets its settings); the kept-open connection hid that
                configured = False
                continue
            t1 = time.monotonic()
            found = detector.detect(frame, LOW_SCORE)
            strong = [p for p in found if p[4] >= MIN_SCORE]
            people = sorted(strong + soft.update(frame, strong, found), key=lambda p: -p[4])
            poses, fall_events = falls.update(people, time.monotonic(), soft.last_moving)
            ms = round((time.monotonic() - t1) * 1000)
            emit({"ok": True, "people": len(people), "conf": round(people[0][4], 3) if people else 0.0,
                  "boxes": [[round(v, 3) for v in p] for p in people], "poses": poses, "falls": fall_events,
                  "ms": ms, "size": [frame.shape[1], frame.shape[0]]})
            if mode[0] == "fast":
                save_preview(frame, people)
        except Exception as e:                      # camera off, Wi-Fi drop, bad frame...
            configured = False
            emit({"ok": False, "err": f"camera not reachable ({type(e).__name__})"})
            time.sleep(3)
        time.sleep(max(0.0, INTERVAL[mode[0]] - (time.monotonic() - t0)))


if __name__ == "__main__":
    sys.exit(main())
