"""Colab Part B: apply Claude's final cut (+ optional Omni Flash export). Vertical or horizontal.

Usage (inside the notebook, Drive mounted):
  python colab_cut.py --slug my-video [--root ...] [--omni] [--omni-max 15]

Reads   results/<slug>/in.mp4          (written by Part A)
        results/<slug>/final_cut.json  (written by Claude: [[start, end], ...] in SOURCE seconds of in.mp4)
Writes  results/<slug>/edit_cut.mp4    final length, -14 LUFS, NOT graded (the grade comes last, in Part C)
        results/<slug>/segments.json   the kept segments, frame-snapped (what captions are timed against)
        with --omni: results/<slug>/omni/to_omni/clip_01.mp4 ... (each <= --omni-max seconds) + omni/omni_plan.json
Omni clips are split AT EXISTING CUTS (jump cuts the viewer already sees), so the seams between edited clips hide
there. A single uninterrupted take longer than the limit is split at its quietest moment.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

import numpy as np

T0 = time.time()
p = argparse.ArgumentParser()
p.add_argument("--slug", required=True)
p.add_argument("--root", default="/content/drive/MyDrive/video-editor")
p.add_argument("--work", default="/content/work_cut")
p.add_argument("--omni", action="store_true")
p.add_argument("--omni-max", type=float, default=15.0)
p.add_argument("--omni-skip", default=None, help="JSON file [[start, end], ...] in OUTPUT seconds: parts NOT sent to Omni "
               "(a call to action Omni refuses to generate: 'click the link'...). They become their own clip (omni/keep/), "
               "covered later by a full-screen animation.")
args = p.parse_args()
RES = os.path.join(args.root, "results", args.slug)
W = args.work
FPS = 30
SR = 16000
os.makedirs(W, exist_ok=True)
log = lambda m: print(f"[{time.time() - T0:5.0f}s] {m}", flush=True)  # noqa: E731


def sh(cmd, text=True):
    r = subprocess.run(cmd, capture_output=True, text=text)
    if r.returncode != 0:
        err = r.stderr if text else r.stderr.decode("utf8", "replace")
        raise RuntimeError(f"{cmd[0]} failed:\n{err[-3000:]}")
    return r


cut_path = os.path.join(RES, "final_cut.json")
if not os.path.exists(cut_path):
    sys.exit(f"Missing {cut_path}: ask Claude Code for the retakes first (step 3 of the workflow).")
IN = os.path.join(W, "in.mp4")
shutil.copy(os.path.join(RES, "in.mp4"), IN)
cut = json.load(open(cut_path))
if isinstance(cut, dict):
    cut = cut["segments"]
snap = lambda t: round(t * FPS) / FPS  # noqa: E731
segs = [(snap(a), snap(b)) for a, b in cut if snap(b) - snap(a) >= 1 / FPS]
# word edges: Whisper ends words early on soft endings ("...ité", "...ي") and sometimes starts them late, so a cut can
# land while the word still sounds ("cut in the middle of the word"). Every kept piece keeps its sound until it really
# fades (end: up to 0.5 s more, 0.9 s for the video's last word, after 0.2 s of real quiet; start: up to 0.12 s
# earlier), never into the next piece.
pcm = sh(["ffmpeg", "-v", "error", "-i", os.path.join(RES, "in.mp4"), "-vn", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-"], text=False).stdout
AIN = np.frombuffer(pcm, dtype=np.float32)
WIN = int(0.02 * SR)
rms_at = lambda t: 20 * np.log10(np.sqrt((AIN[max(0, int(t * SR)):max(0, int(t * SR)) + WIN] ** 2).mean()) + 1e-9) \
    if 0 <= int(t * SR) < len(AIN) - WIN else -120.0  # noqa: E731


def level(a, b):
    x = AIN[int(max(0, a) * SR):int(b * SR)]
    return 20 * np.log10(np.sqrt((x ** 2).mean()) + 1e-9) if len(x) else -120.0


QUIET_S = 0.20  # a word has ended only after 0.2 s of quiet: stop consonants (ق ك ت ب...) have 50-150 ms of silence
#                INSIDE the word ("البلايص قلال" was cut to "قا" on 60 ms of closure)


def fade_end(a, b, limit):
    """first moment after b where the sound stays 25 dB under the piece's speech level for QUIET_S"""
    thr = level(max(a, b - 1.0), b) - 25
    need = round(QUIET_S / 0.02)
    t, quiet = b, 0
    while t < b + limit:
        quiet = quiet + 1 if rms_at(t) < thr else 0
        t += 0.02
        if quiet >= need:
            return t - QUIET_S
    return b + limit


def fade_start(a, b, limit):
    thr = level(a, min(b, a + 1.0)) - 25
    need = round(0.12 / 0.02)
    t, quiet = a, 0
    while t > a - limit:
        quiet = quiet + 1 if rms_at(t - 0.02) < thr else 0
        t -= 0.02
        if quiet >= need:
            return t + 0.12
    return a - limit


moved_e, moved_s, fixed = 0, 0, []
for i, (a, b) in enumerate(segs):
    nxt = segs[i + 1][0] if i + 1 < len(segs) else len(AIN) / SR
    prv = fixed[-1][1] if fixed else 0.0
    last = i == len(segs) - 1
    e = fade_end(a, b, 0.9 if last else 0.5)
    nb = snap(min(nxt - 1 / FPS if not last else nxt, e + 0.06)) if e > b + 0.01 else b
    st0 = fade_start(a, b, 0.12)
    na = snap(max(prv, st0 - 0.02)) if st0 < a - 0.01 else a
    moved_e += nb > b
    moved_s += na < a
    fixed.append((min(na, a), max(nb, b)))
segs = fixed
log(f"word edges: {moved_e} piece end(s) and {moved_s} start(s) moved so no word is cut while it still sounds")
log(f"final cut: {len(segs)} segments, {sum(b - a for a, b in segs):.1f}s")

# ---- render the kept segments (same as render-segments.mjs: frame-snapped, 8 ms fades), no grade ----
parts = os.path.join(W, "parts")
shutil.rmtree(parts, ignore_errors=True)
os.makedirs(parts)
lst = []
for n, (a, b) in enumerate(segs):
    part = os.path.join(parts, f"p{n:04d}.mov")
    sh(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{a:.4f}", "-i", IN, "-t", f"{b - a:.4f}", "-map", "0:v:0", "-map", "0:a:0",
        "-vf", f"fps={FPS},format=yuv420p", "-frames:v", str(round((b - a) * FPS)), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-af", f"afade=t=in:d=0.008,afade=t=out:st={max(0, b - a - 0.008):.4f}:d=0.008", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", part])
    lst.append(f"file '{part}'")
open(os.path.join(parts, "list.txt"), "w").write("\n".join(lst))
RAWCUT = os.path.join(W, "cut-raw.mp4")
sh(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", os.path.join(parts, "list.txt"), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", RAWCUT])

# ---- loudness -14 LUFS / limiter (two-pass, nudged) ----
meas = sh(["ffmpeg", "-hide_banner", "-i", RAWCUT, "-af", "loudnorm=I=-14:TP=-1:LRA=7:print_format=json", "-f", "null", "-"]).stderr
J = json.loads(meas[meas.rindex("{"):meas.rindex("}") + 1])
M = f"measured_I={J['input_i']}:measured_TP={J['input_tp']}:measured_LRA={J['input_lra']}:measured_thresh={J['input_thresh']}:offset={J['target_offset']}"
OUT = os.path.join(W, "edit_cut.mp4")
target, lim = -13.5, 0.7
for _ in range(3):
    sh(["ffmpeg", "-v", "error", "-y", "-i", RAWCUT, "-af",
        f"loudnorm=I={target}:TP=-1.5:LRA=9:{M},aresample=192000,alimiter=limit={lim}:attack=1:release=50:level=false,aresample=48000",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", OUT])
    eb = sh(["ffmpeg", "-hide_banner", "-i", OUT, "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr
    I = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", eb)[-1])
    if abs(I + 14) <= 0.3:
        break
    target += (-14 - I)
    lim = min(0.85, lim + 0.06)
log(f"edit_cut.mp4: {I:.1f} LUFS")
shutil.copy(OUT, os.path.join(RES, "edit_cut.mp4"))
json.dump([[a, b] for a, b in segs], open(os.path.join(RES, "segments.json"), "w"))

# ---- Omni Flash export: <= omni-max seconds, split at existing cuts ----
if args.omni:
    # output-timeline boundaries of each kept segment
    t, bounds = 0.0, []
    for a, b in segs:
        bounds.append((t, t + (b - a)))
        t += b - a
    total = t
    pcm = sh(["ffmpeg", "-v", "error", "-i", OUT, "-f", "f32le", "-ar", str(SR), "-ac", "1", "-"], text=False).stdout
    A = np.frombuffer(pcm, dtype=np.float32)
    db = lambda s, e: 20 * np.log10(np.sqrt((A[int(s * SR):int(e * SR)] ** 2).mean()) + 1e-9)  # noqa: E731
    mx = args.omni_max - 0.2  # margin
    skip = []  # parts not sent to Omni (call to action): hard boundaries, their own clip
    if args.omni_skip and os.path.exists(args.omni_skip):
        for a, b in sorted(json.load(open(args.omni_skip))):
            a, b = max(0.0, a), min(total, b)
            if b - a < 0.2:
                continue
            if skip and a <= skip[-1][1] + 0.3:
                skip[-1] = (skip[-1][0], max(skip[-1][1], b))
            else:
                skip.append((a, b))
    spans, t = [], 0.0
    for a, b in skip:
        if a - t > 0.05:
            spans.append((t, a, True))
        spans.append((max(a, t), b, False))
        t = b
    if total - t > 0.05:
        spans.append((t, total, True))
    cuts_at, flags = [0.0], []
    for sa, sb, om in spans:
        if not om:
            cuts_at.append(sb)
            flags.append(False)
            continue
        loc = [sa]
        for s, e in bounds:
            s, e = max(s, sa), min(e, sb)
            if e <= s:
                continue
            # close the current clip before this segment if adding it would exceed the limit
            if e - loc[-1] > mx and s - loc[-1] > 0.5:
                loc.append(s)
            # a single segment still too long: split it at quiet points
            while e - loc[-1] > mx:
                lo, hi = loc[-1] + mx * 0.6, loc[-1] + mx
                cand = np.arange(lo, hi, 0.02)
                q = min(cand, key=lambda x: db(x - 0.03, x + 0.03))
                loc.append(round(q * FPS) / FPS)
        loc.append(sb)
        for x in loc[1:]:
            cuts_at.append(x)
            flags.append(True)
    # frame-exact boundaries: the clips add up to the cut's REAL frame count
    # (rounding each clip on its own drifted by a few frames -> the Omni join was refused)
    n_out = int(sh(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                    "-of", "csv=p=0", OUT]).stdout.strip())
    ends = [min(n_out, round(x * FPS)) for x in cuts_at[1:]]
    ends[-1] = n_out
    pieces, prev = [], 0
    for e, om in zip(ends, flags):
        if e > prev:
            pieces.append((prev, e, om))
            prev = e
    odir = os.path.join(RES, "omni", "to_omni")
    kdir = os.path.join(RES, "omni", "keep")
    for dd in (odir, kdir, os.path.join(RES, "omni", "from_omni")):
        os.makedirs(dd, exist_ok=True)
    plan, k_omni, k_keep = [], 0, 0
    for fa, fb_, om in pieces:
        a, b, frames = fa / FPS, fb_ / FPS, fb_ - fa
        if om:
            k_omni += 1
            name, dst = f"clip_{k_omni:02d}", os.path.join(odir, f"clip_{k_omni:02d}.mp4")
        else:
            k_keep += 1
            name, dst = f"anim_{k_keep:02d}", os.path.join(kdir, f"anim_{k_keep:02d}.mp4")
        # Omni Flash takes 3 s minimum: a shorter clip gets black frames + silence AT THE END up to 3.0 s; the join
        # (colab_finish) keeps only the first `frames` frames of the Omni result, so the black part is removed again
        pad = max(0, 3 * FPS - frames) if om else 0
        ext = (["-vf", f"tpad=stop_mode=add:stop_duration={pad / FPS + 1:.3f}:color=black", "-af", "apad"] if pad else [])
        sh(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.4f}", "-t", f"{b - a:.4f}", "-i", OUT] + ext + ["-frames:v", str(frames + pad),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart"] + (["-t", f"{(frames + pad) / FPS:.4f}"] if pad else []) + [dst])
        plan.append({"name": name, "startS": round(a, 4), "endS": round(b, 4), "frames": frames, "omni": om, "padFrames": pad})
        if pad:
            log(f"{name} is {b - a:.1f}s: black end added up to 3.0 s for Omni Flash (removed again at the join)")
    if k_keep:
        log(f"{k_keep} call-to-action part(s) kept out of Omni (omni/keep/): a full-screen animation covers them")
    info = json.loads(sh(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-select_streams", "v:0", "-of", "json", OUT]).stdout)
    w, h = info["streams"][0]["width"], info["streams"][0]["height"]
    json.dump({"fps": FPS, "width": w, "height": h, "totalS": round(total, 4), "clips": plan},
              open(os.path.join(RES, "omni", "omni_plan.json"), "w"), indent=1)
    lens = [c["endS"] - c["startS"] for c in plan if c["omni"]]
    log(f"Omni: {len(lens)} clips ({min(lens):.1f}-{max(lens):.1f}s) in results/{args.slug}/omni/to_omni/")
log(f"Part B done in {(time.time() - T0) / 60:.1f} min")
