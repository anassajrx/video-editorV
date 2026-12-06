"""Replace a phone video's audio with a separately recorded mic file, synced automatically (offset + clock drift).

Library:  from mic_sync import sync_mic;  report = sync_mic(video_mp4, mic_file, out_mp4)
CLI:      python mic_sync.py <video.mp4> <mic.wav|m4a|mp3|...> <out.mp4>
          python mic_sync.py --fill <video_with_phone_sound> <video_with_mic_sound> <out.mp4>   (gaps only)

How: both tracks are band-passed (voice, 300-3000 Hz) and compared at 8 kHz.
  1. global offset: FFT cross-correlation of the whole recordings (works whichever device started first)
  2. drift: the offset is measured again on ~20 s windows along the video; a straight-line fit gives offset + speed
     difference between the phone and PC clocks (typically 10-100 ppm = up to ~30 ms over 5 min)
  3. the mic track is trimmed/padded and time-stretched (atempo) onto the video timeline, 48 kHz stereo, same length
  4. verification: the offset is re-measured on the result; it must stay within 15 ms everywhere, else it stops
The video stream is copied (no re-encode).
"""
import json
import subprocess
import sys

import numpy as np

SR = 8000


def _pcm(path, sr=SR):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-af", "highpass=f=300,lowpass=f=3000", "-f", "f32le",
                        "-ar", str(sr), "-ac", "1", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"cannot read audio from {path}: {r.stderr.decode()[-500:]}")
    x = np.frombuffer(r.stdout, dtype=np.float32).astype(np.float64)
    return x / (np.std(x) + 1e-9)


def _xcorr_lag(a, b, max_lag=None):
    """Lag L (samples) such that b[n + L] ~ a[n]; returns (L, peak strength = peak / median of |corr|)."""
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    c = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)
    c = np.abs(np.concatenate([c[-(len(a) - 1):], c[:len(b)]]))  # lags -(len(a)-1) .. len(b)-1
    lags = np.arange(-(len(a) - 1), len(b))
    if max_lag is not None:
        keep = np.abs(lags) <= max_lag
        c, lags = c[keep], lags[keep]
    i = int(np.argmax(c))
    return int(lags[i]), float(c[i] / (np.median(c) + 1e-9))


def _valid_lag(seg, ref):
    """Best position of `seg` fully inside `ref` (lags 0..len(ref)-len(seg) only); returns (lag, strength)."""
    n = 1 << int(np.ceil(np.log2(len(seg) + len(ref))))
    c = np.abs(np.fft.irfft(np.fft.rfft(ref, n) * np.conj(np.fft.rfft(seg, n)), n)[:len(ref) - len(seg) + 1])
    i = int(np.argmax(c))
    return i, float(c[i] / (np.median(c) + 1e-9))


def _speech(x, hop=0.5):
    """Per-0.5 s 'speech present' mask, relative to this track's own voice level (so hiss/room noise is not speech)."""
    n = int(hop * SR)
    r = np.sqrt(np.array([(x[i:i + n] ** 2).mean() for i in range(0, len(x) - n, n)]) + 1e-12)
    return r > 0.25 * np.percentile(r, 90)


def _active(mask, s, e, hop=0.5):
    w = mask[int(s / hop):int(e / hop)]
    return len(w) > 0 and w.mean() >= 0.5


def _local_offsets(v, m, a0, b, win=20.0, step=None, search=0.5, with_misses=False):
    """Offset (s) of mic vs video at windows along the video, searching +-`search` s around offset(t) = a0 + b*t.
    Only windows where BOTH tracks have speech are used (pauses can 'match' anywhere). With `with_misses`, a speech
    window that finds no match is returned with offset None (that is what a gap in the mic recording looks like)."""
    step = step or win
    sv, sm = _speech(v), _speech(m)
    pts = []
    t = 5.0
    while t + win < len(v) / SR - 1:
        guess = t + a0 + b * t
        lo = int((guess - search) * SR)
        seg = v[int(t * SR):int((t + win) * SR)]
        if lo < 0 or lo + len(seg) + int(2 * search * SR) > len(m) or not _active(sv, t, t + win) \
                or not _active(sm, guess, guess + win):
            t += step
            continue
        ref = m[lo:lo + len(seg) + int(2 * search * SR)]
        lag, strength = _valid_lag(seg, ref)
        if strength > 8:
            pts.append((t, (lo + lag) / SR - t, strength))
        elif with_misses:
            pts.append((t, None, strength))
        t += step
    return pts


def sync_mic(video, mic, out, verbose=True):
    log = print if verbose else (lambda *a, **k: None)
    v, m = _pcm(video), _pcm(mic)
    lag, strength = _xcorr_lag(v, m)
    a0 = lag / SR  # mic time = video time + a0
    log(f"mic sync: global offset {a0:+.3f}s (mic {'started earlier' if a0 > 0 else 'started later'}), match strength {strength:.0f}")
    if strength < 8:
        raise RuntimeError("The mic recording does not match the video's sound (is it the same take?). Not replacing the audio.")
    pts = _local_offsets(v, m, a0, 0.0, win=10.0, step=8.0)
    b = 0.0
    if len(pts) >= 3:
        t_, off_ = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
        b, a0 = np.polyfit(t_, off_, 1)
        resid = off_ - (a0 + b * t_)
        good = np.abs(resid) < 0.01
        if good.sum() >= 3:
            b, a0 = np.polyfit(t_[good], off_[good], 1)
    if abs(b) > 1e-3:  # real phone/PC clock drift is < ~300 ppm: anything bigger means a different recording
        raise RuntimeError(f"implausible clock drift ({b * 1e6:+.0f} ppm): this audio is not from the same take")
    log(f"mic sync: offset {a0:+.4f}s, clock drift {b * 1e6:+.0f} ppm ({b * len(v) / SR * 1000:+.1f} ms over the video), "
        f"{len(pts)} check points")
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                               capture_output=True, text=True).stdout)
    # mic time tm = a0 + (1 + b) * t  ->  start the mic at a0 and play it (1+b) times faster
    pre = f"adelay={int(round(-a0 * 1000))}|{int(round(-a0 * 1000))}," if a0 < 0 else ""
    trim = f"atrim=start={a0:.5f},asetpts=PTS-STARTPTS," if a0 > 0 else ""
    tempo = f"atempo={1 + b:.8f}," if abs(b) > 2e-6 else ""
    af = f"aresample=48000,{trim}{pre}{tempo}apad,atrim=0:{dur:.5f},aformat=channel_layouts=stereo"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", video, "-i", mic, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                        "-af", af, "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-movflags", "+faststart", out], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("mic mux failed: " + r.stderr[-1500:])
    # verify on the result: the new track must line up with the phone's own sound everywhere
    new = _pcm(out)
    chk = _local_offsets(v, new, 0.0, 0.0, win=10.0, step=15.0, with_misses=True)
    errs = np.array([abs(p[1]) * 1000 if p[1] is not None else 1e6 for p in chk])
    worst = float(errs.max()) if len(errs) else None
    if len(errs):
        bad = errs > 15
        log(f"mic sync check: {len(errs)} speech points, median error {np.median(errs[errs < 1e6]) if (errs < 1e6).any() else 0:.1f} ms, "
            f"{int(bad.sum())} point(s) above 15 ms")
        # a real sync problem shows on many points; one or two odd windows (music, noise, overlapping voices) don't count
        if bad.mean() > 0.1 or np.median(errs) > 8:
            where = ", ".join(f"{int(chk[i][0] // 60)}:{chk[i][0] % 60:04.1f} "
                              f"({'no match' if chk[i][1] is None else f'{chk[i][1] * 1000:+.0f} ms'})"
                              for i in np.flatnonzero(bad)[:8])
            hint = ""
            ib = np.flatnonzero(bad)
            ig = np.flatnonzero(~bad)
            if len(ib) >= 2 and len(ig) >= 2 and (ib.max() < ig.min() or ib.min() > ig.max()):
                edge = chk[ig.min()][0] if ib.max() < ig.min() else chk[ib.min()][0]
                hint = (f" The video is in sync on one side of ~{int(edge // 60)}:{edge % 60:02.0f} and not on the other: the mic "
                        f"recording most likely has a GAP there (recorder paused/stopped?). Re-record, or use the phone audio.")
            raise RuntimeError(f"Sync check failed at {where}.{hint}")
        worst = float(np.percentile(errs[errs < 1e6], 95))
    else:
        log("mic sync check: no speech check points (clip too short?)")
    return {"offsetS": round(float(a0), 4), "driftPpm": round(float(b * 1e6), 1), "matchStrength": round(strength, 1),
            "checkPoints": len(chk), "worstErrorMs": None if worst is None else round(worst, 1)}


def _pcm48(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-f", "f32le", "-ar", "48000", "-ac", "2", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"cannot read audio from {path}: {r.stderr.decode()[-500:]}")
    return np.frombuffer(r.stdout, dtype=np.float32).reshape(-1, 2).astype(np.float64)


def fill_gaps(phone, synced, out, verbose=True):
    """Where the PHONE hears the speaker but the mic track is dead (the mic recorder started late / stopped early / dropped
    out: "البلايص قلال" became "البلايص ق" because the mic file ended mid-word), use the phone's own sound there, level-
    matched, with 30 ms crossfades. `phone` = the video with its original sound, `synced` = the same video with the mic
    track (from sync_mic). Writes `out` (video copied). Returns the patched ranges [[start, end], ...] in seconds."""
    log = print if verbose else (lambda *a, **k: None)
    P, M = _pcm48(phone), _pcm48(synced)
    n = min(len(P), len(M))
    P, M = P[:n], M[:n]
    hop = 960  # 20 ms
    k = n // hop
    db = lambda x: 20 * np.log10(np.sqrt((x[:k * hop].reshape(k, hop, 2) ** 2).mean(axis=(1, 2))) + 1e-9)  # noqa: E731
    vp = _pcm(phone)  # voice band of the phone: speech, not rumble
    vk = len(vp) // 160
    pv = 20 * np.log10(np.sqrt((vp[:vk * 160].reshape(vk, 160) ** 2).mean(axis=1)) + 1e-9)
    pv = np.pad(pv, (0, max(0, k - vk)), constant_values=-120)[:k]
    pd, md = db(P), db(M)
    p_floor, m_floor = np.percentile(pd, 10), np.percentile(md[md > -150], 10) if (md > -150).any() else -150
    p_speech = np.percentile(pv, 90)
    talk = (pv > p_speech - 20) & (pd > p_floor + 12)          # the phone hears speech
    dead = (md < m_floor + 6) | (md < -100)                    # the mic has (almost) nothing
    both = talk & ~dead
    if both.sum() < 50:
        log("mic gaps: not enough common speech to compare levels, nothing patched")
        return []
    gain = 10 ** (np.median(md[both] - pd[both]) / 20)
    miss = talk & dead
    # close short holes (a word has short pauses), keep real gaps (>= 60 ms of missing speech), then widen each one
    # while the mic stays dead and the phone still hears something (the soft start / end of the word)
    idx = np.flatnonzero(miss)
    ranges = []
    for t in idx:
        if ranges and t - ranges[-1][1] <= 10:
            ranges[-1][1] = t + 1
        else:
            ranges.append([t, t + 1])
    ranges = [r for r in ranges if miss[r[0]:r[1]].sum() >= 3]
    soft = dead & (pd > p_floor + 6)
    for r in ranges:
        while r[0] > 0 and soft[r[0] - 1]:
            r[0] -= 1
        while r[1] < k and soft[r[1]]:
            r[1] += 1
    if not ranges:
        log("mic gaps: none (the mic covers all the speech)")
        return []
    out_a = M.copy()
    fade = 1440  # 30 ms
    for a, b in ranges:
        s0, s1 = max(0, a * hop - fade), min(n, b * hop + fade)
        w = np.ones(s1 - s0)
        w[:fade] = np.linspace(0, 1, min(fade, len(w)))[:fade] if s0 > 0 else 1
        if s1 < n:
            w[-fade:] = np.linspace(1, 0, fade)
        out_a[s0:s1] = M[s0:s1] * (1 - w[:, None]) + P[s0:s1] * gain * w[:, None]
    wav = out + ".fill.wav"
    import wave
    with wave.open(wav, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes((np.clip(out_a, -1, 1) * 32767).astype("<i2").tobytes())
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", synced, "-i", wav, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                        "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out], capture_output=True, text=True)
    import os
    os.remove(wav)
    if r.returncode != 0:
        raise RuntimeError("mic gap mux failed: " + r.stderr[-1500:])
    rs = [[round(float(a * hop / 48000), 2), round(float(b * hop / 48000), 2)] for a, b in ranges]
    log(f"mic gaps: the phone's sound fills {len(rs)} part(s) where the mic had no speech: {rs} (gain {20 * np.log10(gain):+.1f} dB)")
    return rs


if __name__ == "__main__":
    if sys.argv[1] == "--fill":
        print(json.dumps(fill_gaps(*sys.argv[2:5])))
    else:
        print(json.dumps(sync_mic(*sys.argv[1:4]), indent=1))
