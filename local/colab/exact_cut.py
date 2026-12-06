"""Render kept segments into ONE video whose picture and sound match frame for frame.

Gluing separately encoded pieces (concat demuxer) lost a frame here and there (with-price: 3 frames over 15 pieces):
the clips are cut by frame count, so the last clip ended 0.1 s early, inside the last word ("البلايص قلال" -> "البلايص ق"),
and the voice drifted against the lips. Here every piece gives EXACTLY round((b - a) * fps) frames (the last frame is
repeated if the decoder gives fewer) and exactly as much sound, all through one encoder.

render_exact(src, segs, out, fps=30, vf="", crf=16) -> number of frames written (== sum of the pieces)
"""
import os
import subprocess
import wave

import numpy as np

SR = 48000


def _size(src):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0:s=x", src], capture_output=True, text=True).stdout.strip()
    w, h = out.split("x")[:2]
    return int(w), int(h)


def render_exact(src, segs, out, fps=30, vf="", crf=16, on_piece=None):
    chain = f"fps={fps},format=yuv420p" + ("," + vf if vf else "")
    # the size after the filters (a filter may change it): probe one frame
    probe = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{segs[0][0]:.4f}", "-i", src, "-vf", chain, "-frames:v", "1",
                            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], capture_output=True)
    w, h = _size(src)
    if len(probe.stdout) != w * h * 3 // 2:
        raise RuntimeError("exact cut: the video filters change the frame size; not supported")
    fsz = w * h * 3 // 2
    vid = out + ".video.mp4"
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-r", str(fps),
                            "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p", vid],
                           stdin=subprocess.PIPE)
    audio, total = [], 0
    fade = int(0.008 * SR)
    for i, (a, b) in enumerate(segs):
        n = round((b - a) * fps)
        if n < 1:
            continue
        dec = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{a:.4f}", "-t", f"{b - a + 0.5:.4f}", "-i", src, "-an", "-vf", chain,
                                "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE)
        got, last = 0, None
        while got < n:
            fr = dec.stdout.read(fsz)
            if len(fr) < fsz:
                break
            enc.stdin.write(fr)
            last, got = fr, got + 1
        dec.stdout.close()
        dec.wait()
        if last is None:
            raise RuntimeError(f"exact cut: no picture at {a:.2f}s")
        for _ in range(n - got):  # the decoder gave fewer frames: repeat the last one (never shift what follows)
            enc.stdin.write(last)
        ns = round(n / fps * SR)
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.4f}", "-t", f"{n / fps + 0.05:.4f}", "-i", src, "-vn",
                              "-f", "f32le", "-ar", str(SR), "-ac", "2", "-"], capture_output=True).stdout
        x = np.frombuffer(pcm, dtype=np.float32).reshape(-1, 2)[:ns]
        if len(x) < ns:
            x = np.vstack([x, np.zeros((ns - len(x), 2), np.float32)])
        x = x.copy()
        k = min(fade, ns // 2)
        if k:
            ramp = np.linspace(0, 1, k, dtype=np.float32)[:, None]
            x[:k] *= ramp
            x[-k:] *= ramp[::-1]
        audio.append(x)
        total += n
        if on_piece:
            on_piece(i + 1, len(segs))
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError("exact cut: video encode failed")
    wav = out + ".audio.wav"
    with wave.open(wav, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes((np.clip(np.vstack(audio), -1, 1) * 32767).astype("<i2").tobytes())
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", vid, "-i", wav, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                        "-c:a", "aac", "-b:a", "192k", out], capture_output=True, text=True)
    os.remove(vid)
    os.remove(wav)
    if r.returncode != 0:
        raise RuntimeError("exact cut: mux failed: " + r.stderr[-1500:])
    return total
