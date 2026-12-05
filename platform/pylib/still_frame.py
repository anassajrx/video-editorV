"""Pick the stillest, sharpest moment of a video for the "new look" image: hands at rest, no motion blur, whole body visible.

Usage (CLI): python3 still_frame.py <video> <out.jpg>   -> prints the chosen time
"""
import json
import subprocess
import sys

import numpy as np

W, H, FPS = 108, 192, 10


def _duration(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", video],
                         capture_output=True, text=True).stdout
    return float(json.loads(out)["format"]["duration"])


def _lap_var(g):
    g = g.astype(np.float32)
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def still_time(video):
    """Time (s) where the person moves least over ~1.5 s (hands down, no blur), avoiding the first/last 8 %."""
    dur = _duration(video)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-vf", f"fps={FPS},scale={W}:{H},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    n = len(raw) // (W * H)
    if n < 6:
        return dur * 0.3
    f = np.frombuffer(raw[:n * W * H], np.uint8).reshape(n, H, W).astype(np.int16)
    motion = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2))  # motion between frame i and i+1
    motion = np.concatenate([[motion[0]], motion])
    k = max(3, int(1.5 * FPS))
    smooth = np.convolve(motion, np.ones(k) / k, mode="same")  # still over a window: hands at rest, not mid-gesture
    lo, hi = int(n * 0.08), max(int(n * 0.92), int(n * 0.08) + 1)
    cand = np.argsort(smooth[lo:hi])[:8] + lo  # the 8 stillest moments, then the sharpest of them
    best = max(cand, key=lambda i: _lap_var(f[i]) - 40 * motion[i])
    return min(dur - 0.05, best / FPS)


def extract(video, out):
    t = still_time(video)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-q:v", "2", out],
                   check=True)
    return t


if __name__ == "__main__":
    print(f"{extract(sys.argv[1], sys.argv[2]):.2f}")
