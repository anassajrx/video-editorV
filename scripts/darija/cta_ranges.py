"""Find the calls to action ("دخل الرابط", "click the link", "اضغط على الزر"...) in the KEPT cut.

Omni Flash refuses to generate these moments, so they are kept out of the Omni clips; the storyboard covers each one
with a full-screen animation (the voice keeps playing), then the video goes back to the speaker.

Usage: python3 -I scripts/darija/cta_ranges.py <phrases.json> <segments.json> [out.json]
  -> [[start, end], ...] in OUTPUT seconds (timeline of edit_cut.mp4). Prints times only, never the words.
"""
import json
import re
import sys

# the link / button words (Darija, Arabic, French, English); normalised (no harakat, alif forms unified)
TRIGGER = re.compile(r"^(و|ف)?(ال)?(رابط|روابط|لينك|لينكات|ليان|زر|بوطون|بوتون|الوصف|ديسكريبشن|بيو|link|links|lien|liens|bouton|button|"
                     r"description|bio|clique[rz]?|click|cliquez)$")
# the verbs that go with them ("دخل الرابط", "اضغط على...", "كليكي")
VERB = re.compile(r"^(و|ف)?(دخل|ادخل|تدخل|دخلو|دخلي|اضغط|ضغط|تضغط|ضغطو|كليكي|كليك|كليكيو|تكليكي|شوف|تشوف|سير|تسير|مشي|"
                  r"clique[rz]?|click|cliquez|appuie[rz]?|va|allez|check|tap)$")
LINK = re.compile(r"^(على|عل|ف|في|فال|فل|sur|on|the|le|la|dans)$")


def norm(w):
    w = re.sub(r"[ً-ْـ]", "", w or "")
    w = w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"[^\w]", "", w.lower())


def ranges(phrases, segs):
    """Source-time CTA ranges mapped to the output timeline of the kept segments."""
    src = []
    for p in phrases:
        ws = p.get("words") or []
        toks = [norm(w.get("t")) for w in ws]
        for i, t in enumerate(toks):
            if not TRIGGER.match(t):
                continue
            a = i
            while a > 0 and (VERB.match(toks[a - 1]) or LINK.match(toks[a - 1])) and i - a < 3:
                a -= 1
            b = i  # "الرابط اللي لتحت" etc. are not needed: the trigger word ends the call to action
            # boundaries in the gaps around it: the next Omni clip starts exactly on the next word
            s0 = max(ws[a]["s"] - 0.1, ws[a - 1]["e"]) if a > 0 else ws[a]["s"] - 0.1
            e0 = min(ws[b]["e"] + 0.1, ws[b + 1]["s"]) if b + 1 < len(ws) else ws[b]["e"] + 0.1
            src.append((s0, e0))
    out, t = [], 0.0
    for sa, sb in segs:
        for a, b in src:
            lo, hi = max(a, sa), min(b, sb)
            if hi - lo > 0.1:
                out.append([round(t + lo - sa, 3), round(t + hi - sa, 3)])
        t += sb - sa
    out.sort()
    merged = []
    for a, b in out:
        if merged and a <= merged[-1][1] + 0.3:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


if __name__ == "__main__":
    ph = json.load(open(sys.argv[1]))
    ph = ph["phrases"] if isinstance(ph, dict) else ph
    r = ranges(ph, json.load(open(sys.argv[2])))
    if len(sys.argv) > 3:
        json.dump(r, open(sys.argv[3], "w"))
    print(f"call-to-action ranges (output s): {r}")
