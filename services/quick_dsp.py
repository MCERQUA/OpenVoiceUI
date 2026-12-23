"""Light tempo / beat / energy estimate from one audio file: ffmpeg + numpy, about a second of one core.

Run as a script (services/quick_cues.py does, in its own low-priority process): prints one JSON object.
"""
import json
import subprocess
import sys

import numpy as np

SR = 22050
HOP = 256
NFFT = 1024
FPS = SR / HOP
ENV_HZ = 2
# calibration of the onset peak against a tracked reference beat (seconds added to every beat)
LAG = 0.0105
MAX_SECONDS = 600     # a longer song gets no sheet here: it would describe only its start


def decode(path, timeout=30, max_seconds=MAX_SECONDS + 1):
    raw = subprocess.run(
        ['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-protocol_whitelist', 'file,pipe',
         '-i', str(path), '-t', str(max_seconds), '-vn', '-ac', '1', '-ar', str(SR), '-f', 'f32le', '-'],
        check=True, capture_output=True, timeout=timeout).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _bank(n_bands=36, lo=30.0, hi=10000.0):
    """Log-spaced triangular filters over the rfft bins."""
    freqs = np.fft.rfftfreq(NFFT, 1 / SR)
    edges = np.geomspace(lo, hi, n_bands + 2)
    bank = np.zeros((n_bands, len(freqs)), np.float32)
    for i in range(n_bands):
        a, b, c = edges[i:i + 3]
        bank[i] = np.clip(np.minimum((freqs - a) / (b - a), (c - freqs) / (c - b)), 0, None)
        if not bank[i].any():
            bank[i, np.argmin(abs(freqs - b))] = 1
    return bank, edges[1:-1]


def _chroma_map():
    freqs = np.fft.rfftfreq(NFFT, 1 / SR)
    m = np.zeros((12, len(freqs)), np.float32)
    for k, f in enumerate(freqs):
        if 100 <= f <= 2000:
            m[int(round(12 * np.log2(f / 440.0))) % 12, k] = 1
    return m


def spectra(y):
    """-> (log band energies [frames, bands], chroma [frames, 12], band centres)."""
    pad = np.concatenate([np.zeros(NFFT // 2, np.float32), y, np.zeros(NFFT // 2, np.float32)])
    frames = np.lib.stride_tricks.sliding_window_view(pad, NFFT)[::HOP]
    window = np.hanning(NFFT).astype(np.float32)
    bank, centres = _bank()
    cmap = _chroma_map()
    bands, chroma = [], []
    for i in range(0, len(frames), 1024):
        mag = np.abs(np.fft.rfft(frames[i:i + 1024] * window, axis=1)).astype(np.float32)
        bands.append(mag @ bank.T)
        chroma.append(mag @ cmap.T)
    return np.log1p(10 * np.concatenate(bands)), np.concatenate(chroma), centres


def _moving_mean(x, n):
    return np.convolve(x, np.ones(n) / n, mode='same')


def onset_envelope(bands, mask=None):
    b = bands if mask is None else bands[:, mask]
    flux = np.zeros(len(b))
    flux[1:] = np.maximum(b[1:] - b[:-1], 0).mean(axis=1)
    flux = np.maximum(flux - _moving_mean(flux, int(FPS * 0.4) | 1), 0)
    return flux / (flux.std() + 1e-9)


def tempo_period(onset, prior_bpm=130.0, spread=0.9):
    """Beat period in frames: autocorrelation with its harmonics, weighted toward a usual tempo."""
    x = onset - onset.mean()
    n = 1
    while n < 2 * len(x):
        n *= 2
    ac = np.fft.irfft(np.abs(np.fft.rfft(x, n)) ** 2)[:len(x)]
    ac = ac / (len(x) - np.arange(len(x)) + 1.0)
    lags = np.arange(FPS * 60 / 210, FPS * 60 / 55, 0.25)
    grid = np.arange(len(ac))

    def at(m):
        return np.interp(lags * m, grid, ac, right=0.0)

    score = at(1) + 0.5 * at(2) + 0.25 * at(4) + 0.25 * at(0.5)
    weight = np.exp(-0.5 * (np.log2(60 * FPS / lags / prior_bpm) / spread) ** 2)
    return float(lags[int(np.argmax(np.maximum(score, 0) * weight))])


def certain_tempo(onset, period):
    """Trust the tempo only when both halves of the song and two other tempo priors agree with it."""
    half = len(onset) // 2
    others = (tempo_period(onset[:half]), tempo_period(onset[half:]),
              tempo_period(onset, 90.0), tempo_period(onset, 170.0))
    return all(any(abs(p / period / v - 1) <= 0.03 for v in (1, 2, 0.5)) for p in others)


# Beats that are not clearly stronger than the points halfway between them are often half a beat off.
# Threshold taken from 40 tuning songs; on 100 other songs it dropped 3 of 7 with bad beats (3 of the
# 5 that were 100 ms or more off) and 1 of 93 good ones.
ON_BEAT_MIN = 1.1436


def on_beat(onset, times):
    """Onset strength on the beats over that halfway between them."""
    if len(times) <= 16:
        return 0.0

    def mean_at(t):
        idx = np.clip((t * FPS).astype(int), 0, len(onset) - 1)
        return float(np.mean([onset[max(0, i - 3):i + 4].max() for i in idx]))

    return mean_at(times[:-1]) / (mean_at((times[:-1] + times[1:]) / 2) + 1e-9)


def track(onset, period, tight=300.0):
    """Dynamic-programming beat tracker (Ellis 2007). -> beat frame indices."""
    k = np.arange(-int(period / 4), int(period / 4) + 1)
    local = np.convolve(onset, np.exp(-0.5 * (k * 32.0 / period) ** 2), mode='same')
    lo, hi = int(round(period / 2)), int(round(period * 2))
    gaps = np.arange(hi, lo - 1, -1)
    cost = -tight * np.log(gaps / period) ** 2
    total = local.copy()
    back = np.full(len(local), -1)
    for i in range(lo, len(local)):
        a = max(0, i - hi)
        cand = total[a:i - lo + 1] + cost[len(cost) - (i - lo + 1 - a):]
        j = int(np.argmax(cand))
        if cand[j] > 0:
            total[i] += cand[j]
            back[i] = a + j
    tail = max(0, len(total) - int(period * 2))
    i = tail + int(np.argmax(total[tail:]))
    out = []
    while i >= 0:
        out.append(i)
        i = back[i]
    return out[::-1]


def refine(onset, beats):
    """Frame indices -> seconds, with each beat placed between frames by a parabola on its peak."""
    out = []
    for i in beats:
        a, b = max(1, i - 3), min(len(onset) - 1, i + 4)
        if b <= a:
            continue
        j = a + int(np.argmax(onset[a:b]))
        l, c, r = onset[j - 1], onset[j], onset[j + 1]
        d = l - 2 * c + r
        off = 0.5 * (l - r) / d if d < 0 else 0.0
        out.append((j + max(-0.5, min(0.5, off))) / FPS)
    return np.array(out)


def regular_grid(t):
    """Generated music mostly keeps one tempo: replace jittery peaks by a locally straight grid."""
    if len(t) < 8:
        return t
    step = np.median(np.diff(t))
    n = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(np.diff(t) / step)))])
    out = t.copy()
    for i in range(len(t)):
        a, b = max(0, i - 16), min(len(t), i + 17)
        x, y = n[a:b], t[a:b]
        w = np.ones(len(x))
        for _ in range(4):
            slope, inter = np.polyfit(x, y, 1, w=w)
            res = np.abs(y - (slope * x + inter))
            w = np.minimum(1.0, 0.015 / (res + 1e-9))
        fit = slope * n[i] + inter
        if abs(fit - t[i]) < 0.12:
            out[i] = fit
    return out


def downbeat(times, bands, chroma, centres, margin=0.2):
    """Which of the four beat positions starts the bar (kick weight and chord changes), or None.

    Named only when it wins clearly, both halves of the song agree and the kick alone agrees: without
    that check it is right about half the time."""
    if len(times) < 24:
        return None
    idx = np.clip((times * FPS).astype(int), 0, len(bands) - 1)
    low = onset_envelope(bands, centres < 160)
    kick = np.array([low[max(0, i - 4):i + 5].max() for i in idx])
    seg = np.array([chroma[a:max(a + 1, b)].mean(axis=0) for a, b in zip(idx, idx[1:])])
    seg /= np.linalg.norm(seg, axis=1, keepdims=True) + 1e-9
    change = np.zeros(len(idx))
    change[1:-1] = 1 - (seg[1:] * seg[:-1]).sum(axis=1)

    def score(a, b):
        c, k = change[a:b], kick[a:b]
        return np.array([c[(m - a) % 4::4].mean() / (c.mean() + 1e-9)
                         + 0.3 * k[(m - a) % 4::4].mean() / (k.mean() + 1e-9) for m in range(4)])

    n = len(idx)
    whole = score(0, n)
    best = int(np.argmax(whole))
    second = np.sort(whole)[-2]
    agree = (whole[best] - second >= margin
             and int(np.argmax(score(0, n // 2))) == best and int(np.argmax(score(n // 2, n))) == best
             and int(np.argmax([kick[m::4].mean() for m in range(4)])) == best)
    return best if agree else None


def envelope(y):
    hop = SR // ENV_HZ
    return [float(np.sqrt(np.mean(y[i:i + hop] ** 2))) for i in range(0, len(y), hop)]


def analyse(path, timeout=60):
    y = decode(path, timeout=timeout)
    if len(y) > SR * MAX_SECONDS:
        return {'too_long': True}
    if len(y) < SR * 5:
        raise ValueError('too short')
    duration = len(y) / SR
    bands, chroma, centres = spectra(y)
    onset = onset_envelope(bands)
    period = tempo_period(onset)
    times = regular_grid(refine(onset, track(onset, period))) + LAG
    # nothing is heard before the sound starts
    env = envelope(y)
    loud = 0.05 * (np.percentile(env, 95) if env else 0)
    times = times[(times >= 0) & (times <= duration)]
    certain = certain_tempo(onset, period) and on_beat(onset, times) >= ON_BEAT_MIN
    times = times[[env[min(len(env) - 1, int(t * ENV_HZ))] > loud for t in times]] if len(times) else times
    down = downbeat(times, bands, chroma, centres)
    hop = int(FPS / ENV_HZ)
    return {'certain': bool(certain), 'duration': round(duration, 2), 'mix': env, 'beats': [round(float(t), 3) for t in times],
            'downbeat': down,
            'onset': [round(float(onset[i:i + hop].max()), 2) for i in range(0, len(onset) - hop + 1, hop)]}


if __name__ == '__main__':
    print(json.dumps(analyse(sys.argv[1])))
