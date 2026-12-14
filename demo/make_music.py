#!/usr/bin/env python3
"""Original synthwave soundtrack for the Human Sense Super short (59 s, 120 BPM).

Everything is synthesized here from sine/saw/noise, so the track is free to use anywhere.
Sections follow the video's cues (see demo/short.html):
  0-3.5 intro pings | 3.5 beat drops (Wi-Fi radar) | 14.5 claps join (camera AI)
  24.5 calm (lying down) | 34.5 tension | 36 alarm + drop (FALL) | 41 dreamy arps (glasses)
  50 groove (Bluetooth) | 55 outro

    python3 demo/make_music.py out.wav          (needs numpy)
"""
import sys, wave
import numpy as np

SR, BPM, LEN = 44100, 120, 59.0
BEAT = 60 / BPM
N = int(SR * LEN)
L = np.zeros(N); R = np.zeros(N)
rng = np.random.default_rng(7)


def note(n):            # MIDI note -> Hz
    return 440.0 * 2 ** ((n - 69) / 12)


def env(n, a=0.005, d=0.1, s=0.0, r=0.05, hold=None):
    """ADSR envelope of n samples."""
    t = np.arange(n) / SR
    hold = hold if hold is not None else n / SR
    e = np.where(t < a, t / max(a, 1e-6), s + (1 - s) * np.exp(-(t - a) / max(d, 1e-6)))
    rel = t > hold
    e[rel] *= np.exp(-(t[rel] - hold) / max(r, 1e-6))
    return e


def lowpass(x, cutoff):
    """One-pole low-pass; cutoff may be a number or an array (sweeps)."""
    c = np.broadcast_to(np.asarray(cutoff, float), x.shape)
    a = 1 - np.exp(-2 * np.pi * c / SR)
    y = np.empty_like(x); acc = 0.0
    for i in range(len(x)):
        acc += a[i] * (x[i] - acc); y[i] = acc
    return y


def put(sig, t, pan=0.0, gain=1.0):
    i = int(t * SR)
    if i >= N: return
    sig = sig[: N - i] * gain
    L[i:i + len(sig)] += sig * (1 - pan) ** 0.5 * 0.9
    R[i:i + len(sig)] += sig * (1 + pan) ** 0.5 * 0.9


def saw(f, n, detune=0.0):
    t = np.arange(n) / SR
    out = np.zeros(n)
    for d in ((-detune, 0, detune) if detune else (0,)):
        ph = (t * f * (1 + d)) % 1.0
        out += 2 * ph - 1
    return out / (3 if detune else 1)


def kick(t, g=1.0):
    n = int(0.35 * SR); tt = np.arange(n) / SR
    f = 50 + 110 * np.exp(-tt * 28)
    s = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 9)
    put(np.tanh(s * 2.2) * 0.9, t, 0, g)


def clap(t, g=1.0):
    n = int(0.25 * SR); tt = np.arange(n) / SR
    s = rng.standard_normal(n) * (np.exp(-tt * 22) + 0.5 * np.exp(-((tt - 0.012) * 300) ** 2))
    s = s - lowpass(s, 900)
    put(s * 0.32, t, 0.1, g)


def hat(t, g=1.0, open_=False):
    n = int((0.18 if open_ else 0.05) * SR); tt = np.arange(n) / SR
    s = rng.standard_normal(n); s = s - lowpass(s, 6000)
    put(s * np.exp(-tt * (18 if open_ else 70)) * 0.16, t, -0.25, g)


def bass(t, m, dur, g=1.0, grit=1.0):
    n = int(dur * SR)
    s = saw(note(m), n) + 0.6 * np.sin(2 * np.pi * note(m - 12) * np.arange(n) / SR)
    s = lowpass(s, 380 + 900 * env(n, 0.002, 0.08) * grit)
    put(np.tanh(s * (1 + grit)) * env(n, 0.003, 0.2, 0.7, 0.03, dur * 0.85) * 0.42, t, 0, g)


def pluck(t, m, g=1.0, pan=0.0, bright=2500):
    n = int(0.5 * SR)
    s = lowpass(saw(note(m), n, 0.004), bright * env(n, 0.001, 0.12, 0.15) + 200)
    put(s * env(n, 0.002, 0.18, 0.0) * 0.22, t, pan, g)


def pad(t, chord, dur, g=1.0, cutoff=1400):
    n = int(dur * SR)
    s = sum(saw(note(m), n, 0.006) for m in chord) / len(chord)
    s = lowpass(s, cutoff)
    put(s * env(n, 0.6, 1.0, 1.0, 0.8, dur - 0.6) * 0.30, t, -0.3, g)
    put(s * env(n, 0.6, 1.0, 1.0, 0.8, dur - 0.6) * 0.30, t + 0.012, 0.3, g)   # widen


def ping(t, m=93, g=1.0):           # radar "ping": sine with a long shimmer and an echo
    n = int(1.6 * SR); tt = np.arange(n) / SR
    s = np.sin(2 * np.pi * note(m) * tt) * np.exp(-tt * 3.5) + 0.3 * np.sin(2 * np.pi * note(m + 7) * tt) * np.exp(-tt * 5)
    put(s * 0.28, t, -0.2, g); put(s * 0.12, t + 0.375, 0.3, g); put(s * 0.05, t + 0.75, -0.3, g)


def riser(t, dur, g=1.0):
    n = int(dur * SR); tt = np.arange(n) / SR
    s = rng.standard_normal(n)
    s = lowpass(s, 300 + 7000 * (tt / dur) ** 2)
    put(s * (tt / dur) ** 2 * 0.25, t, 0, g)


def alarm(t, g=1.0):                # two-tone alert stab
    for k, m in enumerate((88, 83, 88, 83)):
        n = int(0.22 * SR)
        s = np.sign(np.sin(2 * np.pi * note(m) * np.arange(n) / SR)) * 0.5
        put(lowpass(s, 3000) * env(n, 0.003, 0.15, 0.5, 0.02, 0.18) * 0.2, t + k * 0.24, 0.15 * (-1) ** k, g)


# A minor progression, one bar (4 beats) per chord: Am F C G   (root MIDI, triad)
PROG = [(45, (57, 60, 64)), (41, (57, 60, 65)), (48, (55, 60, 64)), (43, (55, 59, 62))]
PROG2 = [(41, (57, 60, 65)), (43, (55, 59, 62)), (45, (57, 60, 64)), (45, (57, 60, 64))]
ARP = [0, 7, 12, 15, 12, 7, 3, 7]   # minor-ish arpeggio steps over the chord root (+24)


def section(t0, t1, prog, drums="full", arp=True, bright=2500, grit=1.0, pad_cut=1400):
    beats = int(round((t1 - t0) / BEAT))
    for b in range(beats):
        t = t0 + b * BEAT
        root, chord = prog[(b // 4) % len(prog)]
        if b % 4 == 0:
            pad(t, chord, 4 * BEAT + 0.4, 0.8, pad_cut)
        if drums in ("full", "clap", "half"):
            if drums != "half" or b % 2 == 0:
                kick(t)
            hat(t + BEAT / 2, 1.0, open_=(b % 4 == 3))
            if drums == "clap" and b % 2 == 1:
                clap(t)
            if drums == "full":
                hat(t + BEAT / 4, 0.5); hat(t + 3 * BEAT / 4, 0.5)
        if drums in ("full", "clap"):
            bass(t, root, BEAT / 2 - 0.02, 1.0, grit); bass(t + BEAT / 2, root + (12 if b % 2 else 0), BEAT / 2 - 0.02, 0.9, grit)
        elif drums == "half":
            bass(t, root, BEAT - 0.05, 0.7, 0.3)
        if arp:
            for k in range(2):
                step = ARP[(2 * b + k) % len(ARP)]
                pluck(t + k * BEAT / 2, root + 24 + step, 0.9, 0.35 * (-1) ** k, bright)


# --- arrangement -------------------------------------------------------------------------------
pad(0.0, (57, 60, 64), 3.6, 0.9, 900); ping(0.25); ping(1.75, 98); riser(1.5, 2.0, 0.8)
section(3.5, 14.5, PROG, "full", arp=True, bright=1800)            # Wi-Fi radar
ping(9.0, 96, 0.8)
section(14.5, 24.5, PROG, "clap", arp=True, bright=3200)           # camera AI
section(24.5, 34.5, PROG, "half", arp=True, bright=1100, pad_cut=900)   # lying down: calm
for k in range(3):                                                 # tension: heartbeat + riser
    kick(34.5 + k * 0.5, 0.55); kick(34.5 + k * 0.5 + 0.18, 0.35)
riser(34.5, 1.5, 1.2)
alarm(36.0); clap(36.0, 1.4)
section(36.0, 41.0, PROG, "clap", arp=False, grit=2.2)             # FALL DETECTED drop
section(41.0, 50.0, PROG2, "full", arp=True, bright=4200, pad_cut=2200)  # glasses: dreamy
ping(41.0, 100, 0.7)
section(50.0, 55.0, PROG, "clap", arp=True, bright=2600)           # Bluetooth finder
pad(55.0, (57, 60, 64), 4.0, 1.0, 1100); ping(55.0); ping(56.5, 98, 0.6); kick(55.0, 0.8)

# --- master: gentle compression, fades, -1 dBFS ---------------------------------------------------
mix = np.stack([L, R], 1)
mix = np.tanh(mix * 1.3) / np.tanh(1.3)
fade = np.ones(N); fi, fo = int(0.05 * SR), int(2.5 * SR)
fade[:fi] = np.linspace(0, 1, fi); fade[-fo:] = np.linspace(1, 0, fo) ** 1.5
mix *= fade[:, None]
mix *= 0.89 / np.max(np.abs(mix))
out = sys.argv[1] if len(sys.argv) > 1 else "human-sense-short-music.wav"
with wave.open(out, "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes((mix * 32767).astype("<i2").tobytes())
print("wrote", out, f"{LEN:.0f} s")
