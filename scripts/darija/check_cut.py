"""Check Claude's take choice BEFORE the cut is rendered (the mistakes seen on a real video, Dec 2026).

Usage:
  python3 -I scripts/darija/check_cut.py <phrases.json> <segments.json>   -> exit 1 if an ERROR is found

ERROR  a phrase is only PARTLY kept: a removal cuts into a sentence (lost "واش عارف" at a take's start)
ERROR  a lone blip is kept: < 1.2 s of speech isolated by > 1.5 s (noise, transcription ghosts at the start/end)
WARN   an earlier take is kept while a later take of the same sentence was removed (the user's LAST take is the
       best by default: switch, or justify it in cut-decisions.md)
WARN   two takes of the same sentence are both kept

Prints phrase numbers and times only (never the words: the logs can be public); read transcript.txt for the text.
"""
import difflib
import json
import re
import sys

ph_path, seg_path = sys.argv[1], sys.argv[2]
P = json.load(open(ph_path))["phrases"]
K = [tuple(x) for x in json.load(open(seg_path))]


def mmss(t):
    return f"{int(t // 60)}:{t % 60:05.2f}"


def kept(s, e):
    return sum(max(0.0, min(e, b) - max(s, a)) for a, b in K)


def norm(t):
    t = re.sub(r"[ً-ْـ]", "", t or "")  # harakat, tatweel
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"[^\w\s]", " ", t.lower()).split()


def text(p):
    return p.get("moulsot") or p.get("text") or ""


errors, warns = [], []
frac = []
for i, p in enumerate(P):
    d = max(1e-6, p["e"] - p["s"])
    f = kept(p["s"], p["e"]) / d
    frac.append(f)
    if 0.08 < f < 0.88 and d > 0.35:
        errors.append(f"phrase #{i} ({mmss(p['s'])}-{mmss(p['e'])}) is only {f * 100:.0f}% kept: a removal cuts into this "
                      f"sentence. Keep it whole (move the removal edge to a pause before/after it) or remove it whole.")

# a removed phrase glued to a kept one (no pause) that is NOT a restart of the same words = part of the kept take
W0 = [norm(text(p)) for p in P]
for i, p in enumerate(P):
    if frac[i] > 0.08 or not W0[i]:
        continue
    for j in (i - 1, i + 1):
        if not (0 <= j < len(P)) or frac[j] < 0.88 or not W0[j]:
            continue
        gap = P[j]["s"] - p["e"] if j > i else p["s"] - P[j]["e"]
        if gap > 0.15:
            continue
        n = len(W0[i])
        restart = W0[j][:n] == W0[i] if j > i else W0[j][-n:] == W0[i]
        near = difflib.SequenceMatcher(None, W0[i], W0[j][:n] if j > i else W0[j][-n:]).ratio() >= 0.75
        if not (restart or near):
            side = "start" if j > i else "end"
            errors.append(f"phrase #{i} ({mmss(p['s'])}-{mmss(p['e'])}) is removed but it is glued (no pause) to the {side} "
                          f"of kept phrase #{j}, and it is not a restart of the same words: it is very likely the {side} "
                          f"of that sentence. Keep it (move the removal edge before it).")

# lone blips: clusters of kept segments (gaps < 1.5 s) shorter than 1.2 s in total
clusters, cur = [], []
for a, b in sorted(K):
    if cur and a - cur[-1][1] > 1.5:
        clusters.append(cur)
        cur = []
    cur.append((a, b))
if cur:
    clusters.append(cur)
for c in clusters:
    tot = sum(b - a for a, b in c)
    if tot < 1.2:
        errors.append(f"kept {mmss(c[0][0])}-{mmss(c[-1][1])} is a lone blip of {tot:.2f} s (noise, breath or a "
                      f"transcription ghost): remove it.")

# takes of the same sentence
W = [norm(text(p)) for p in P]
for i in range(len(P)):
    if len(W[i]) < 2:
        continue
    for j in range(i + 1, min(len(P), i + 25)):
        if len(W[j]) < 2:
            continue
        r = difflib.SequenceMatcher(None, W[i], W[j]).ratio()
        cover = len(W[j]) >= 0.8 * len(W[i])
        if r < 0.75 or not cover:
            continue
        if frac[i] >= 0.88 and frac[j] <= 0.08:
            warns.append(f"phrase #{i} ({mmss(P[i]['s'])}) is kept but a LATER take #{j} ({mmss(P[j]['s'])}) of the same "
                         f"sentence is removed: the user's last take is the best by default. Switch, or justify in cut-decisions.md.")
        if frac[i] >= 0.88 and frac[j] >= 0.88:
            warns.append(f"phrases #{i} ({mmss(P[i]['s'])}) and #{j} ({mmss(P[j]['s'])}) look like two takes of the same "
                         f"sentence and BOTH are kept: keep only the best (the last, by default).")

for e in errors:
    print("ERROR " + e)
for w in warns:
    print("WARN  " + w)
print(f"check_cut: {len(errors)} error(s), {len(warns)} warning(s), {len(K)} kept segments, "
      f"{sum(b - a for a, b in K):.1f} s kept")
sys.exit(1 if errors else 0)
