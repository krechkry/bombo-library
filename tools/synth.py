#!/usr/bin/env python3
"""Sound effects made by this script for the Bombo Library: the editing sounds no CC0 source has in good shape
(risers, downers, braams, reverse swells, glitches, 8-bit, tape stop...). Made from plain math, so they belong
to nobody: released as CC0 with the rest of the repo.

Deterministic: the same name always makes the same file (fixed random seeds).

    python3 tools/synth.py <out dir> [name ...]      # all sounds, or only the named ones
    python3 tools/synth.py --list

Needs numpy and scipy.
"""
import sys
import os
import wave
import numpy as np
from scipy import signal

SR = 44100


# MARK: building blocks

def t_(dur):
    return np.arange(int(dur * SR)) / SR


def rng(seed):
    return np.random.default_rng(seed)


def noise(dur, seed, color="white"):
    x = rng(seed).standard_normal(int(dur * SR))
    if color == "pink":
        f = np.fft.rfftfreq(len(x), 1 / SR)
        X = np.fft.rfft(x) / np.sqrt(np.maximum(f, 20))
        x = np.fft.irfft(X, len(x))
    elif color == "brown":
        x = np.cumsum(x)
        x = signal.sosfilt(signal.butter(1, 20, "hp", fs=SR, output="sos"), x)
    return x / (np.abs(x).max() + 1e-9)


def osc(freq, dur, shape="sine", phase=0.0):
    """freq: number or array (glide). Band-limited enough for our use (saw/square via additive up to 8 kHz)."""
    n = int(dur * SR)
    f = np.broadcast_to(np.asarray(freq, dtype=float), (n,)) if np.ndim(freq) == 0 else np.asarray(freq)[:n]
    ph = 2 * np.pi * np.cumsum(f) / SR + phase
    if shape == "sine":
        return np.sin(ph)
    if shape in ("saw", "square"):
        out = np.zeros(n)
        fmax = float(np.max(f))
        kmax = max(1, int(8000 / max(fmax, 1)))
        for k in range(1, kmax + 1):
            if shape == "square" and k % 2 == 0:
                continue
            out += np.sin(k * ph) / k
        return out * (2 / np.pi if shape == "saw" else 4 / np.pi)
    if shape == "rawsquare":   # hard 8-bit square
        return np.sign(np.sin(ph))
    if shape == "tri":
        return 2 / np.pi * np.arcsin(np.sin(ph))
    raise ValueError(shape)


def env_adsr(n, a, d, s, r, sus_level=0.7):
    a, d, r = int(a * SR), int(d * SR), int(r * SR)
    hold = max(0, n - a - d - r)
    e = np.concatenate([np.linspace(0, 1, a, endpoint=False), np.linspace(1, sus_level, d, endpoint=False),
                        np.full(hold, sus_level), np.linspace(sus_level, 0, r)])
    return np.pad(e, (0, max(0, n - len(e))))[:n]


def expdecay(n, tau):
    return np.exp(-np.arange(n) / (tau * SR))


def fade(x, fin=0.003, fout=0.02):
    x = x.copy()
    a, b = min(int(fin * SR), len(x) // 2), min(int(fout * SR), len(x) // 2)
    if a:
        x[:a] *= np.linspace(0, 1, a)[:, None] if x.ndim == 2 else np.linspace(0, 1, a)
    if b:
        x[-b:] *= np.linspace(1, 0, b)[:, None] if x.ndim == 2 else np.linspace(1, 0, b)
    return x


def filt(x, kind, freq, order=2):
    sos = signal.butter(order, freq, kind, fs=SR, output="sos")
    return signal.sosfilt(sos, x)


def sweep_filter(x, centers, q=1.5, kind="bp"):
    """Time-varying filter in the STFT domain. centers: center (bp) or cutoff (lp/hp) per sample."""
    nper = 1024
    f, tt, Z = signal.stft(x, SR, nperseg=nper, noverlap=nper * 3 // 4)
    idx = np.clip((tt * SR).astype(int), 0, len(centers) - 1)
    c = np.asarray(centers)[idx][None, :]
    F = f[:, None] + 1e-3
    if kind == "bp":
        bw = c / q
        g = 1 / (1 + ((F - c) / (bw / 2)) ** 2)
    elif kind == "lp":
        g = 1 / np.sqrt(1 + (F / c) ** 4)
    else:
        g = 1 / np.sqrt(1 + (c / F) ** 4)
    _, y = signal.istft(Z * g, SR, nperseg=nper, noverlap=nper * 3 // 4)
    return y[: len(x)] if len(y) >= len(x) else np.pad(y, (0, len(x) - len(y)))


def reverb(x, seconds=2.0, mix=0.3, seed=7, bright=6000, pre=0.012):
    """Stereo plate-ish reverb: convolution with decaying filtered noise. x mono or stereo -> stereo."""
    if x.ndim == 1:
        x = np.stack([x, x], 1)
    n = int(seconds * SR)
    r = rng(seed)
    out = np.zeros((len(x) + n, 2))
    for ch in range(2):
        ir = r.standard_normal(n) * np.exp(-np.arange(n) / (seconds / 6.9 * SR))
        ir = filt(ir, "lp", bright)
        ir = np.concatenate([np.zeros(int(pre * SR)), ir])[:n]
        ir /= np.sqrt(np.sum(ir ** 2)) + 1e-9
        wet = signal.fftconvolve(x[:, ch], ir)[: len(out)]
        out[: len(wet), ch] += mix * wet
        out[: len(x), ch] += (1 - mix) * x[:, ch]
    return out


def pan(x, p):
    """p: -1 left .. 1 right, number or array."""
    p = np.broadcast_to(np.asarray(p, dtype=float), x.shape) if np.ndim(p) == 0 else np.asarray(p)
    a = (p + 1) * np.pi / 4
    return np.stack([x * np.cos(a), x * np.sin(a)], 1)


def stereo(x, width=0.0, seed=3):
    if x.ndim == 2:
        return x
    if width <= 0:
        return np.stack([x, x], 1)
    d = int(0.011 * SR)
    y = np.concatenate([np.zeros(d), x])[: len(x)]
    return np.stack([x + width * y, x - width * y], 1) / (1 + width)


def norm(x, peak_db=-1.0):
    p = np.abs(x).max()
    return x / (p + 1e-12) * 10 ** (peak_db / 20)


def softclip(x, drive=1.5):
    return np.tanh(x * drive) / np.tanh(drive)


def mix(*parts):
    n = max(len(p) for p in parts)
    st = any(p.ndim == 2 for p in parts)
    out = np.zeros((n, 2) if st else n)
    for p in parts:
        q = stereo(p) if st and p.ndim == 1 else p
        out[: len(q)] += q
    return out


def at(x, sec, total=None):
    pad = int(sec * SR)
    y = np.concatenate([np.zeros((pad,) + x.shape[1:]), x])
    if total:
        n = int(total * SR)
        y = np.pad(y, [(0, max(0, n - len(y)))] + [(0, 0)] * (x.ndim - 1))[:n]
    return y


def midi(m):
    return 440.0 * 2 ** ((m - 69) / 12)


# MARK: the sounds

def whoosh(dur, lo, hi, seed, width=0.7, panmove=1.4, q=1.2, body=0.0):
    n = int(dur * SR)
    x = noise(dur, seed, "pink")
    t = np.linspace(0, 1, n)
    bell = np.sin(np.pi * t ** 0.8) ** 2.2   # rises a bit faster than it falls
    centers = lo * (hi / lo) ** np.sin(np.pi * t) ** 1.5
    y = sweep_filter(x, centers, q=q) * bell
    if body:
        y += body * filt(noise(dur, seed + 1, "brown"), "lp", 300) * bell
    st = pan(y, np.linspace(-panmove / 2, panmove / 2, n))
    return fade(norm(reverb(st, 0.6, 0.12, seed)), 0.002, 0.05)


def riser(dur, seed, tonal=True, top=2400.0):
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    build = t ** 2.2
    nz = sweep_filter(noise(dur, seed), 200 * (top * 4 / 200) ** t, kind="hp") * build
    parts = [0.7 * nz]
    if tonal:
        f = 110 * (8) ** (t ** 1.6)
        for i, det in enumerate((-0.6, 0.0, 0.7)):
            parts.append(0.18 * osc(f * 2 ** (det / 12 / 4), dur, "saw") * build)
        parts.append(0.25 * osc(f / 2, dur, "sine") * build)
    y = mix(*parts)
    y = sweep_filter(y, 600 + 8000 * t ** 2, kind="lp")
    trem = 1 + 0.25 * np.sin(2 * np.pi * (2 + 14 * t ** 2) * t * dur) * t
    y = y * trem
    st = stereo(y, 0.6)
    st = reverb(st, 1.2, 0.2, seed)[:n + int(0.25 * SR)]
    st[n:] *= np.linspace(1, 0, len(st) - n)[:, None] ** 3   # stops on the cut, tiny tail
    return fade(norm(st), 0.05, 0.01)


def downer(dur, seed, tonal=True):
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    e = (1 - t) ** 1.8
    nz = sweep_filter(noise(dur, seed), 9000 * (150 / 9000) ** t, kind="lp") * e
    parts = [0.6 * nz]
    if tonal:
        f = 880 * (1 / 16) ** (t ** 0.7)
        parts.append(0.35 * osc(f, dur, "saw") * e)
        parts.append(0.5 * osc(f / 2, dur, "sine") * e)
    y = softclip(mix(*parts), 1.2)
    return fade(norm(reverb(stereo(y, 0.5), 1.5, 0.25, seed)), 0.002, 0.2)


def boom(seed, dur=3.0, sub=55.0, drop=0.5, bright=2500, tail=2.5, crack=0.6):
    n = int(dur * SR)
    t = t_(dur)
    f = sub * (1 + 2.5 * np.exp(-t / 0.04)) * (1 - drop * (1 - np.exp(-t / 0.6)))
    body = osc(f, dur) * expdecay(n, 0.55)
    hit = filt(noise(dur, seed), "lp", bright) * expdecay(n, 0.09) * crack
    y = softclip(body + hit, 2.0)
    return fade(norm(reverb(stereo(y, 0.3), tail, 0.28, seed, bright=3000)), 0.0005, 0.3)


def metal_hit(seed, dur=4.0):
    n = int(dur * SR)
    r = rng(seed)
    parts = [boom(seed, dur, sub=48, tail=0.1, crack=0.9)[:n, 0] * 0.8]
    for k in range(9):
        fr = 180 * (1.0 + k * 0.73 + r.uniform(-0.08, 0.08)) ** 1.35
        parts.append(0.2 / (1 + k * 0.4) * osc(fr, dur) * expdecay(n, 0.5 + r.uniform(0, 1.2)))
    y = mix(*parts)
    return fade(norm(reverb(stereo(y, 0.4), 3.0, 0.35, seed)), 0.0005, 0.3)


def reverse_swell(dur, seed, metallic=True):
    """A cymbal (or pad) hit played backwards: swells up and stops."""
    n = int(dur * SR)
    x = filt(noise(dur, seed), "hp", 3000) * expdecay(n, dur / 4)
    if metallic:
        # ring-modulated noise: a shimmer, not steady tones
        r = rng(seed)
        ring = sum(osc(r.uniform(2500, 9000), dur) for _ in range(6)) / 6
        x += 0.6 * filt(noise(dur, seed + 1), "hp", 2000) * ring * expdecay(n, dur / 3)
    x = reverb(x, 1.2, 0.3, seed)[:n]
    y = x[::-1]
    return fade(norm(y), 0.05, 0.004)


def braam(seed, dur=4.0, root=41):
    """Big low brass blast: detuned saws, filter opens on the attack, long tail."""
    n = int(dur * SR)
    t = t_(dur)
    parts = []
    for i, (m, amp) in enumerate(((root, 0.5), (root + 12, 0.35), (root + 7, 0.25), (root + 19, 0.12))):
        for det in (-0.08, 0.0, 0.09):
            f = midi(m + det) * (1 - 0.01 * (1 - np.exp(-t / 0.3)))
            parts.append(amp * osc(f, dur, "saw", phase=rng(seed + i).uniform(0, 6)))
    y = mix(*parts)
    cut = 300 + 3200 * np.exp(-t / 0.5) + 400 * np.exp(-t / 2.0)
    y = sweep_filter(y, cut, kind="lp")
    y = softclip(y * env_adsr(n, 0.06, 0.6, 0, 1.8, 0.55), 2.2)
    y = mix(y, 0.5 * osc(midi(root - 12), dur) * env_adsr(n, 0.02, 0.5, 0, 1.5, 0.6))
    return fade(norm(reverb(stereo(y, 0.5), 3.5, 0.33, seed, bright=4000)), 0.002, 0.4)


def drone(seed, dur=12.0, root=38, dark=True):
    n = int(dur * SR)
    t = t_(dur)
    r = rng(seed)
    parts = []
    for m in (root, root + 7, root + 12, root + (15 if dark else 16)):
        for _ in range(2):
            lfo = 1 + 0.002 * np.sin(2 * np.pi * r.uniform(0.05, 0.2) * t + r.uniform(0, 6))
            parts.append(0.2 * osc(midi(m) * lfo, dur, "saw", r.uniform(0, 6)))
    y = mix(*parts)
    y = sweep_filter(y, 350 + 250 * np.sin(2 * np.pi * 0.07 * t) ** 2, kind="lp")
    y += 0.15 * filt(noise(dur, seed, "brown"), "lp", 200)
    y *= env_adsr(n, 2.0, 0.1, 0, 2.5, 1.0)
    return fade(norm(reverb(stereo(y, 0.8), 3.0, 0.35, seed), -3), 0.5, 1.0)


def tension(seed, dur=6.0):
    """High string-like cluster, tremolo, slowly creeping up."""
    n = int(dur * SR)
    t = t_(dur)
    r = rng(seed)
    parts = []
    for m in (76, 77, 83, 64):
        for _ in range(3):
            f = midi(m + 0.5 * t / dur) * (1 + 0.004 * np.sin(2 * np.pi * r.uniform(4.5, 6) * t))
            parts.append(0.1 * osc(f, dur, "saw", r.uniform(0, 6)))
    y = mix(*parts)
    y = filt(y, "lp", 5000) * (0.6 + 0.4 * np.sin(2 * np.pi * 11 * t) ** 2)
    y *= np.linspace(0.2, 1, n) ** 1.5 * env_adsr(n, 0.8, 0.1, 0, 0.6, 1.0)
    return fade(norm(reverb(stereo(y, 0.6), 2.2, 0.3, seed), -2), 0.3, 0.6)


def tick(seed, freq=2500, dur=0.06, body=900):
    n = int(dur * SR)
    x = filt(noise(dur, seed), "bp", [freq * 0.7, freq * 1.4]) * expdecay(n, 0.004)
    x += 0.5 * osc(body, dur) * expdecay(n, 0.008)
    return x


def clock(seed, dur=8.0, bpm=60, tock=True, count=False):
    out = np.zeros(int(dur * SR))
    step = 60 / bpm
    k = 0
    while k * step < dur - 0.1:
        hi = (k % 2 == 0) or not tock
        x = tick(seed + k, 3200 if hi else 2200, body=1300 if hi else 800)
        i = int(k * step * SR)
        out[i:i + len(x)] += x[: len(out) - i]
        k += 1
    y = reverb(out, 0.4, 0.12, seed)
    return fade(norm(y[: int(dur * SR)]), 0.0, 0.05)


def countdown(seed, beeps=3):
    out = np.zeros(int((beeps + 1.4) * SR))
    for k in range(beeps + 1):
        last = k == beeps
        d = 0.9 if last else 0.18
        f = 1320 if last else 880
        x = osc(f, d, "sine") * env_adsr(int(d * SR), 0.004, 0.05, 0, 0.12 if not last else 0.5, 0.8)
        x += 0.25 * osc(2 * f, d, "sine") * expdecay(int(d * SR), 0.05)
        i = int(k * SR)
        out[i:i + len(x)] += x
    return fade(norm(reverb(out, 0.6, 0.12, seed)), 0, 0.05)


def shutter(seed, motor=False):
    dur = 0.35 if not motor else 0.9
    out = np.zeros(int(dur * SR))
    def clack(s, f, a):
        x = filt(noise(0.05, s), "bp", [f * 0.6, f * 1.6]) * expdecay(int(0.05 * SR), 0.005) * a
        x += 0.4 * a * osc(f / 3, 0.05) * expdecay(int(0.05 * SR), 0.006)
        return x
    events = [(0.0, 4200, 1.0), (0.09, 2600, 0.8)]
    if motor:
        events.append((0.13, 0, 0))
    for i, (s, f, a) in enumerate(events):
        if not f:
            continue
        c = clack(seed + i, f, a)
        j = int(s * SR)
        out[j:j + len(c)] += c
    if motor:
        w = int(0.12 * SR)
        m = (osc(190 + 120 * np.linspace(0, 1, int(0.5 * SR)), 0.5, "saw") * 0.12
             * np.sin(np.linspace(0, np.pi, int(0.5 * SR))))
        m = filt(m + 0.05 * noise(0.5, seed), "bp", [300, 4000])
        out[w + int(0.06 * SR): w + int(0.06 * SR) + len(m)] += m
    return fade(norm(reverb(out, 0.25, 0.08, seed)), 0, 0.02)


def ding(seed, notes=(84, 91), gap=0.12, decay=0.9):
    dur = gap * (len(notes) - 1) + decay * 2.5
    out = np.zeros(int(dur * SR))
    for k, m in enumerate(notes):
        d = decay * 2.5
        n = int(d * SR)
        f = midi(m)
        mod = 2.0 * np.sin(2 * np.pi * f * 3.5 * t_(d)) * expdecay(n, 0.15)
        x = np.sin(2 * np.pi * f * t_(d) + mod) * expdecay(n, decay)
        x += 0.2 * osc(f * 2.76, d) * expdecay(n, decay / 4)
        i = int(k * gap * SR)
        out[i:i + n] += x[: len(out) - i] * (0.8 if k else 1)
    return fade(norm(reverb(out, 1.0, 0.18, seed)), 0.001, 0.1)


def pop(seed, f0=500, f1=1400, dur=0.12):
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    f = f0 * (f1 / f0) ** (t ** 0.5)
    x = osc(f, dur) * np.sin(np.pi / 2 * np.minimum(t * 12, 1)) * expdecay(n, dur / 3)
    x += 0.3 * filt(noise(dur, seed), "bp", [800, 4000]) * expdecay(n, 0.004)
    return fade(norm(stereo(x)), 0.0005, 0.01)


def bubbles(seed, count=6, dur=1.2):
    out = np.zeros(int(dur * SR))
    r = rng(seed)
    for k in range(count):
        b = pop(seed + k, r.uniform(300, 700), r.uniform(900, 2200), r.uniform(0.05, 0.1))[:, 0]
        i = int(r.uniform(0, dur - 0.15) * SR)
        out[i:i + len(b)] += b * r.uniform(0.4, 1)
    return fade(norm(reverb(out, 0.4, 0.12, seed)), 0, 0.03)


def glitch(seed, dur=0.8, density=12):
    r = rng(seed)
    n = int(dur * SR)
    out = np.zeros(n)
    i = 0
    while i < n:
        seg = int(r.uniform(0.01, dur / density * 2) * SR)
        kind = r.integers(0, 5)
        tt = t_(seg / SR)
        if kind == 0:
            x = osc(r.uniform(100, 3000), seg / SR, "rawsquare")
        elif kind == 1:
            x = noise(seg / SR, int(r.integers(0, 1e6)))
        elif kind == 2:
            x = osc(r.uniform(2000, 8000) * (1 - tt * 4).clip(0.2), seg / SR, "saw")
        elif kind == 3:
            x = np.zeros(seg)
        else:
            base = osc(r.uniform(200, 900), 0.008, "square")
            x = np.tile(base, seg // len(base) + 1)[:seg]
        bits = int(r.integers(2, 6))
        x = np.round(x * 2 ** bits) / 2 ** bits
        x *= r.uniform(0.4, 1)
        x = np.pad(x, (0, max(0, seg - len(x))))[:seg]
        m = min(seg, n - i)
        out[i:i + m] += x[:m]
        i += seg
    hold = int(r.integers(2, 12))
    out = np.repeat(out[::hold], hold)[:n]
    st = pan(out, np.where(np.arange(n) // int(0.04 * SR) % 2, 0.5, -0.5))
    return fade(norm(st, -3), 0.001, 0.01)


def static(seed, dur=3.0, crackle=True):
    n = int(dur * SR)
    x = 0.5 * filt(noise(dur, seed), "bp", [300, 7000])
    if crackle:
        r = rng(seed)
        c = np.zeros(n)
        idx = r.integers(0, n, int(dur * 120))
        c[idx] = r.uniform(-1, 1, len(idx))
        x += filt(c, "hp", 1500) * 2
    hum = 0.06 * osc(50, dur, "saw")
    y = (x + hum) * (0.85 + 0.15 * filt(noise(dur, seed + 1), "lp", 8))
    return fade(norm(stereo(y, 0.4), -3), 0.02, 0.05)


def tape_stop(seed, dur=1.4, chord=(48, 55, 60, 64)):
    """A chord that slows down to a stop, like a tape or a turntable switched off."""
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    speed = (1 - t) ** 1.6
    parts = [0.25 * osc(midi(m) * speed, dur, "saw") for m in chord]
    parts.append(0.4 * osc(midi(chord[0] - 12) * speed, dur, "sine"))
    y = sweep_filter(mix(*parts), 200 + 4000 * speed, kind="lp") * (0.3 + 0.7 * speed)
    return fade(norm(stereo(y, 0.5)), 0.003, 0.05)


def vhs_rewind(seed, dur=2.0):
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    warble = 1 + 0.03 * np.sin(2 * np.pi * 7 * t * dur)
    y = 0.3 * osc(1800 * warble, dur, "saw") + 0.4 * filt(noise(dur, seed), "bp", [1500, 6000])
    y = filt(y, "hp", 600) * env_adsr(n, 0.05, 0.1, 0, 0.1, 1.0)
    return fade(norm(stereo(y, 0.5), -2), 0.01, 0.05)


def chip(notes, step=0.07, shape="rawsquare", tail=0.25, glide=False, duty_seed=0, vib=0.0):
    """8-bit sound from a list of midi notes."""
    dur = step * len(notes) + tail
    out = np.zeros(int(dur * SR))
    for k, m in enumerate(notes):
        d = step + (tail if k == len(notes) - 1 else 0)
        n = int(d * SR)
        f = midi(m)
        if glide and k + 1 < len(notes):
            f = np.linspace(midi(m), midi(notes[k + 1]), n)
        if vib:
            f = f * (1 + vib * np.sin(2 * np.pi * 12 * t_(d)))
        x = 0.5 * osc(f, d, shape)
        x *= env_adsr(n, 0.002, 0.03, 0, min(0.05, d / 2) if k + 1 < len(notes) else tail, 0.8)
        i = int(k * step * SR)
        out[i:i + n] += x[: len(out) - i]
    return fade(norm(out, -3), 0.001, 0.02)


def jump8(seed):
    d = 0.32
    f = np.geomspace(midi(60), midi(84), int(d * SR))
    x = 0.5 * osc(f, d, "rawsquare") * env_adsr(int(d * SR), 0.002, 0.05, 0, 0.15, 0.7)
    return fade(norm(x, -3), 0.001, 0.02)


def laser8(seed):
    d = 0.35
    f = np.geomspace(midi(96), midi(60), int(d * SR))
    x = 0.5 * osc(f, d, "rawsquare") * expdecay(int(d * SR), 0.12)
    return fade(norm(x, -3), 0.001, 0.02)


def drum_kick(dur=0.5):
    n = int(dur * SR)
    t = t_(dur)
    f = 50 + 120 * np.exp(-t / 0.03)
    return osc(f, dur) * expdecay(n, 0.15) + 0.2 * filt(noise(dur, 1), "lp", 3000) * expdecay(n, 0.005)


def drum_snare(seed, dur=0.35, tone=190):
    n = int(dur * SR)
    return (0.5 * osc(tone, dur) * expdecay(n, 0.05)
            + 0.8 * filt(noise(dur, seed), "hp", 1500) * expdecay(n, 0.07))


def drum_tom(freq, dur=0.5):
    n = int(dur * SR)
    t = t_(dur)
    return osc(freq * (1 + 0.5 * np.exp(-t / 0.02)), dur) * expdecay(n, 0.18)


def cymbal(seed, dur=2.5, crash=True):
    n = int(dur * SR)
    r = rng(seed)
    x = filt(noise(dur, seed), "hp", 4000) * expdecay(n, 0.5 if crash else 0.2)
    ring = sum(osc(r.uniform(3000, 9000), dur) for _ in range(6)) / 6
    x += 0.5 * filt(noise(dur, seed + 1), "hp", 3000) * ring * expdecay(n, 0.35 if crash else 0.12)
    return x


def rimshot(seed):
    """ba dum tss"""
    total = 3.4
    y = np.zeros(int(total * SR))
    def put(x, s, a=1.0):
        i = int(s * SR)
        y[i:i + len(x)] += a * x[: len(y) - i]
    put(drum_snare(seed, tone=210), 0.0, 0.9)
    put(drum_tom(150), 0.16, 0.9)
    put(drum_kick(), 0.42, 1.0)
    put(drum_snare(seed + 1, tone=180), 0.42, 0.6)
    put(cymbal(seed, 2.8), 0.42, 0.7)
    return fade(norm(reverb(y, 0.8, 0.15, seed)), 0, 0.2)


def sad_trombone(seed):
    """wah wah wah waaah"""
    notes = [(55, 0.45), (54, 0.45), (53, 0.45), (52, 1.5)]
    total = sum(d for _, d in notes) + 0.5
    y = np.zeros(int(total * SR))
    s = 0.0
    for k, (m, d) in enumerate(notes):
        n = int(d * SR)
        tt = t_(d)
        vib = 1 + (0.012 * np.sin(2 * np.pi * 5.5 * tt) * np.clip(tt / 0.4, 0, 1) if k == 3 else 0)
        f = midi(m) * vib
        x = osc(f, d, "saw")
        wah = 500 + 1800 * np.sin(np.pi * np.clip(tt / 0.35, 0, 1)) ** 2
        x = sweep_filter(x, wah, kind="lp")
        x *= env_adsr(n, 0.03, 0.08, 0, 0.12 if k < 3 else 0.5, 0.8)
        i = int(s * SR)
        y[i:i + n] += x[: len(y) - i]
        s += d
    return fade(norm(reverb(softclip(y, 1.4), 1.0, 0.15, seed)), 0.005, 0.2)


def slide_whistle(seed, up=True, dur=0.9):
    n = int(dur * SR)
    t = np.linspace(0, 1, n)
    lo, hi = midi(72), midi(96)
    f = (lo * (hi / lo) ** t) if up else (hi * (lo / hi) ** t)
    f = f * (1 + 0.01 * np.sin(2 * np.pi * 6 * t * dur))
    x = osc(f, dur) + 0.05 * filt(noise(dur, seed), "bp", [1000, 4000])
    x *= env_adsr(n, 0.03, 0.05, 0, 0.1, 0.9)
    return fade(norm(reverb(x, 0.5, 0.12, seed)), 0.005, 0.03)


def boing(seed, f0=180, dur=0.9, depth=0.45, rate=16):
    n = int(dur * SR)
    t = t_(dur)
    f = f0 * (1 + depth * np.sin(2 * np.pi * rate * t) * np.exp(-t / 0.35)) * (1 + 0.3 * np.exp(-t / 0.05))
    x = osc(f, dur, "tri") * expdecay(n, 0.3)
    return fade(norm(reverb(x, 0.4, 0.1, seed)), 0.001, 0.05)


def bonk(seed):
    d = 0.4
    n = int(d * SR)
    t = t_(d)
    x = osc(420 * (1 + 0.8 * np.exp(-t / 0.01)), d) * expdecay(n, 0.06)
    x += 0.6 * filt(noise(d, seed), "bp", [600, 3000]) * expdecay(n, 0.006)
    x += 0.4 * osc(1250, d) * expdecay(n, 0.04)
    return fade(norm(reverb(x, 0.3, 0.1, seed)), 0, 0.03)


def honk(seed):
    d = 0.55
    n = int(d * SR)
    x = osc(midi(57), d, "square") + 0.6 * osc(midi(57) * 1.5, d, "square")
    x = filt(x, "bp", [400, 2500]) * env_adsr(n, 0.01, 0.05, 0, 0.08, 0.9)
    return fade(norm(softclip(x, 2)), 0.002, 0.03)


def heartbeat(seed, beats=4, bpm=72):
    step = 60 / bpm
    total = beats * step + 0.5
    y = np.zeros(int(total * SR))
    for k in range(beats):
        for off, a in ((0, 1.0), (0.28, 0.7)):
            x = drum_kick(0.35) * a
            x = filt(x, "lp", 120)
            i = int((k * step + off) * SR)
            y[i:i + len(x)] += x[: len(y) - i]
    return fade(norm(reverb(y, 0.6, 0.1, seed)), 0, 0.1)


def whoosh_hit(seed):
    w = whoosh(0.7, 250, 3500, seed, body=0.3)
    b = boom(seed + 5, 2.5, sub=50, tail=2.0)
    return fade(norm(mix(w, at(b, 0.55))), 0.002, 0.3)


# name -> (maker, title). Titles are English; the curated list gives the Czech ones.
SOUNDS = {
    # 1 whooshes
    "whoosh-fast-1": (lambda: whoosh(0.35, 400, 5000, 11), "Fast whoosh"),
    "whoosh-fast-2": (lambda: whoosh(0.28, 700, 7000, 12, q=2.0), "Fast whoosh, bright"),
    "whoosh-fast-3": (lambda: whoosh(0.45, 250, 3500, 13, body=0.4), "Fast whoosh, deep"),
    "whoosh-slow-1": (lambda: whoosh(1.4, 200, 2500, 21), "Slow whoosh"),
    "whoosh-slow-2": (lambda: whoosh(2.2, 150, 1800, 22, q=0.9, body=0.5), "Slow whoosh, wide"),
    "whoosh-slow-3": (lambda: whoosh(1.0, 300, 4500, 23, q=2.5), "Slow whoosh, airy"),
    "whoosh-transition-1": (lambda: whoosh_hit(31), "Whoosh into hit"),
    "whoosh-transition-2": (lambda: mix(whoosh(0.9, 200, 6000, 32), at(reverse_swell(0.9, 33, False) * 0.5, 0.0)),
                            "Whoosh transition"),
    "whoosh-transition-3": (lambda: whoosh(0.6, 120, 9000, 34, q=3.0, panmove=2.0), "Whoosh pass by"),
    # 2 transitions
    "riser-1": (lambda: riser(2.0, 41), "Riser 2 s"),
    "riser-2": (lambda: riser(4.0, 42), "Riser 4 s"),
    "riser-3": (lambda: riser(8.0, 43), "Riser 8 s"),
    "riser-4": (lambda: riser(3.0, 44, tonal=False), "Noise riser 3 s"),
    "riser-5": (lambda: riser(6.0, 45, tonal=False, top=4000), "Noise riser 6 s"),
    "downer-1": (lambda: downer(1.5, 51), "Downlifter short"),
    "downer-2": (lambda: downer(3.0, 52), "Downlifter long"),
    "downer-3": (lambda: downer(2.0, 53, tonal=False), "Noise downlifter"),
    "impact-1": (lambda: boom(61), "Boom"),
    "impact-2": (lambda: boom(62, sub=42, drop=0.7, tail=3.5), "Deep boom"),
    "impact-3": (lambda: boom(63, dur=2.0, sub=70, bright=6000, tail=1.2, crack=1.0), "Punchy impact"),
    "reverse-1": (lambda: reverse_swell(1.5, 71), "Reverse cymbal short"),
    "reverse-2": (lambda: reverse_swell(3.0, 72), "Reverse cymbal long"),
    "reverse-3": (lambda: reverse_swell(2.0, 73, False), "Reverse swell"),
    "hit-1": (lambda: metal_hit(81), "Cinematic hit"),
    "hit-2": (lambda: metal_hit(82, 5.0), "Cinematic hit, metal"),
    "hit-3": (lambda: norm(mix(boom(83, sub=45), 0.35 * reverb(cymbal(84, 3.0), 2.0, 0.3, 84))), "Trailer hit"),
    # 3 clicks and UI
    "pop-1": (lambda: pop(91), "Pop"),
    "pop-2": (lambda: pop(92, 300, 900, 0.1), "Pop, low"),
    "pop-3": (lambda: pop(93, 800, 2400, 0.08), "Pop, high"),
    "bubble-1": (lambda: bubbles(101), "Bubbles"),
    "bubble-2": (lambda: pop(102, 350, 1600, 0.18), "Bubble"),
    "ding-1": (lambda: ding(111, (84, 91)), "Notification"),
    "ding-2": (lambda: ding(112, (88,), decay=1.2), "Ding"),
    "ding-3": (lambda: ding(113, (79, 84, 88), gap=0.09, decay=0.6), "Message"),
    "ding-4": (lambda: ding(114, (91, 86), gap=0.14, decay=0.5), "Alert"),
    # 4 mechanical
    "shutter-1": (lambda: shutter(121), "Camera shutter"),
    "shutter-2": (lambda: shutter(122, motor=True), "Camera shutter and wind"),
    "clock-1": (lambda: clock(131), "Clock ticking"),
    "clock-2": (lambda: clock(132, 6.0, 120, tock=False), "Fast ticking"),
    # 5 cinematic
    "braam-1": (lambda: braam(141), "Braam"),
    "braam-2": (lambda: braam(142, 5.0, root=36), "Braam, deep"),
    "braam-3": (lambda: braam(143, 3.0, root=43), "Braam, short"),
    "drone-1": (lambda: drone(151), "Dark drone"),
    "drone-2": (lambda: drone(152, 12.0, root=45, dark=False), "Calm drone"),
    "tension-1": (lambda: tension(161), "Tension strings"),
    "tension-2": (lambda: heartbeat(162), "Heartbeat"),
    "countdown-1": (lambda: countdown(171), "Countdown beeps"),
    "countdown-2": (lambda: clock(172, 5.0, 90, tock=True), "Ticking clock, tense"),
    # 6 comic
    "boing-1": (lambda: boing(181), "Boing"),
    "boing-2": (lambda: boing(182, 120, 1.2, 0.6, 12), "Boing, big"),
    "cartoon-1": (lambda: slide_whistle(191, True), "Slide whistle up"),
    "cartoon-2": (lambda: slide_whistle(192, False), "Slide whistle down"),
    "cartoon-3": (lambda: bonk(193), "Bonk"),
    "cartoon-4": (lambda: honk(194), "Honk"),
    "fail-1": (lambda: sad_trombone(201), "Sad trombone"),
    "rimshot-1": (lambda: rimshot(211), "Rimshot, ba dum tss"),
    # 7 glitch and digital
    "glitch-1": (lambda: glitch(221), "Glitch"),
    "glitch-2": (lambda: glitch(222, 0.4, 8), "Glitch, short"),
    "glitch-3": (lambda: glitch(223, 1.5, 20), "Glitch, long"),
    "glitch-4": (lambda: glitch(224, 0.25, 4), "Glitch hit"),
    "static-1": (lambda: static(231), "TV static"),
    "static-2": (lambda: static(232, 2.0, False), "Radio noise"),
    "vhs-1": (lambda: tape_stop(241), "Tape stop"),
    "vhs-2": (lambda: vhs_rewind(242), "VHS rewind"),
    "vhs-3": (lambda: tape_stop(243, 0.8, (45, 52, 57, 60)), "Tape stop, short"),
    "8bit-1": (lambda: chip([83, 88], 0.08, tail=0.35), "8-bit coin"),
    "8bit-2": (lambda: jump8(252), "8-bit jump"),
    "8bit-3": (lambda: chip([60, 64, 67, 72, 76, 79, 84], 0.05, tail=0.3), "8-bit power up"),
    "8bit-4": (lambda: chip([67, 66, 65, 64, 63, 62, 61, 60], 0.09, tail=0.5, vib=0.01), "8-bit game over"),
    "8bit-5": (lambda: laser8(255), "8-bit laser"),
}


def write_wav(path, x):
    x = np.clip(x, -1, 1)
    if x.ndim == 1:
        x = np.stack([x, x], 1)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())


def make(name, out_dir):
    fn, _ = SOUNDS[name]
    p = os.path.join(out_dir, name + ".wav")
    write_wav(p, fn())
    return p


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        for k, (_, t) in SOUNDS.items():
            print(k, t)
        return
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    names = sys.argv[2:] or list(SOUNDS)
    for n in names:
        make(n, out)
        print(n, file=sys.stderr)


if __name__ == "__main__":
    main()
