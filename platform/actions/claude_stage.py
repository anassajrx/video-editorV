"""Claude stages on a GitHub runner, with real progress in the job's status.json.

  python3 platform/actions/claude_stage.py storyboard <job_folder_id>
  python3 platform/actions/claude_stage.py post <job_folder_id>     (after the user's Omni Flash clips: Kaggle, then storyboard)
  python3 platform/actions/claude_stage.py final <job_folder_id>

With Omni Flash and/or Change background ticked, "storyboard" first runs the "cut" stage (Claude picks the takes,
colab_cut.py renders the ungraded cut + the <=15 s Omni clips) and then either waits for the user's Omni clips
(stage "omni") or goes straight to the Kaggle "post" kernel (Omni join + background swap + grade) and the storyboard.

storyboard: fetch the Kaggle prep results -> Claude (retakes + cut, captions, graphics plan, storyboard.png) ->
            save the work to Drive jobs/<slug>/storyboard/ -> status "waiting_review".
final:      fetch prep + storyboard work + the user's review (review.json) -> Claude applies the notes, SFX, QA ->
            this script renders (real frame progress) -> limiter -> jobs/<slug>/final/<slug>.mp4 + .srt -> email.

Claude reports which step it is on with `python3 platform/actions/progress.py <step>`; its tool calls become the
status message. Every number shown is real (bytes, frames); Claude's own steps have no fake percentage.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "pylib"))
from drive import Drive  # noqa: E402
from status import Status, now_iso  # noqa: E402

PROGRESS_FILE = "/tmp/ve-progress.json"
OUT = os.path.join(REPO, "platform-out")

STAGES = {  # (id, label, weight %, typical seconds for a ~1 min video: the remaining-time estimate of Claude's steps)
    "cut": [("fetch", "Download the prep results", 10, 40), ("retakes", "Claude: choose the takes", 45, 240),
            ("cut", "Render the cut (+ Omni clips)", 30, 120), ("upload", "Save to Drive", 15, 60)],
    "storyboard": [("fetch", "Download the prep results", 8, 60), ("retakes", "Claude: choose the takes", 14, 300),
                   ("cut", "Cut, loudness, grade", 14, 240), ("captions", "Claude: captions", 18, 300),
                   ("graphics", "Claude: graphics plan + face check", 18, 420), ("storyboard", "Claude: storyboard", 16, 360),
                   ("upload", "Save to Drive", 12, 90)],
    "revise": [("fetch", "Download the work", 8, 60), ("notes", "Claude: apply your notes", 45, 600),
               ("storyboard", "Claude: new storyboard", 35, 360), ("upload", "Save to Drive", 12, 90)],
    "final": [("fetch", "Download the work", 6, 60), ("notes", "Claude: apply your notes", 20, 600),
              ("sfx", "Claude: music + sound effects", 8, 240), ("qa", "Claude: checks (face rule, stills)", 10, 300),
              ("render", "Render the video", 40, 300), ("master", "Final loudness + preview", 6, 60), ("upload", "Save to Drive", 10, 90)],
}


def sh(cmd, **kw):
    print("+", " ".join(cmd) if isinstance(cmd, list) else cmd, flush=True)
    return subprocess.run(cmd, check=True, cwd=REPO, **kw)


def fetch_folder(d, folder, dest, st, step, skip=()):
    files = [f for f in d.children(folder) if f["mimeType"] != "application/vnd.google-apps.folder" and f["name"] not in skip]
    total = sum(int(f.get("size", 0)) for f in files)
    done = 0
    st.update(step, 0, total, "bytes")
    os.makedirs(dest, exist_ok=True)
    for f in files:
        d.download(f["id"], os.path.join(dest, f["name"]),
                   on_progress=lambda a, b, d0=done: st.update(step, d0 + a, total, "bytes"))
        done += int(f.get("size", 0))
    return {f["name"]: f["id"] for f in files}


def upload_files(d, paths, folder, st, step):
    total = sum(os.path.getsize(p) for p in paths)
    sent = 0
    st.update(step, 0, total, "bytes")
    for p in paths:
        d.upload(p, folder, on_progress=lambda a, b, s0=sent: st.update(step, s0 + a, total, "bytes"))
        sent += os.path.getsize(p)
    st.finish_step(step)


def changed_files():
    """Files Claude created/changed in the repo (the edit), minus raw media and outputs."""
    out = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=REPO, capture_output=True, text=True).stdout
    keep = []
    for line in out.splitlines():
        p = line[3:].strip().strip('"')
        if " -> " in p:
            p = p.split(" -> ")[1]
        if p.startswith(("platform-out/", "out/", "node_modules/", ".whisper/")) or "/raw/" in p:
            continue
        if os.path.isfile(os.path.join(REPO, p)) and os.path.getsize(os.path.join(REPO, p)) < 50e6:
            keep.append(p)
    return keep


def run_claude(prompt, st, first_step, budget_min):
    if os.path.isdir(LIVE):  # the user watches the work live on the website
        prompt += LIVE_NOTE
    """claude -p with stream-json; tool calls -> status message; progress.py -> current step."""
    if os.path.exists(PROGRESS_FILE):
        os.remove(PROGRESS_FILE)
    st.update(first_step, message="Claude is starting")
    st.console("claude -p (Claude Code, your Pro subscription) started")
    stop = threading.Event()

    def watch():
        last = None
        while not stop.wait(1):
            try:
                p = json.load(open(PROGRESS_FILE))
            except (OSError, ValueError):
                continue
            key = json.dumps(p, sort_keys=True)
            if key != last:
                last = key
                st.update(p["step"], p.get("done"), p.get("total"), p.get("unit"), message=p.get("message"))
                st.log(f"step {p['step']}: {p.get('message') or ''}".strip())

    threading.Thread(target=watch, daemon=True).start()
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"]
    pr = subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    result, t0 = None, time.time()
    for line in pr.stdout:
        try:
            ev = json.loads(line)
        except ValueError:
            print(line, end="", flush=True)
            continue
        if ev.get("type") == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "text" and c.get("text", "").strip():
                    st.console("Claude: " + c["text"].strip().replace("\n", " ")[:380])  # private Drive only, not printed
                if c.get("type") == "tool_use":
                    inp = c.get("input", {})
                    what = inp.get("description") or os.path.basename(str(inp.get("file_path") or "")) or ""
                    if not what and inp.get("command"):
                        what = str(inp["command"]).strip().split("\n")[0].split("<<")[0][:60]
                    msg = f"Claude: {c['name']} {what}".strip()
                    print(msg, flush=True)  # tool names/commands only, never transcript text
                    st.update(st.st["current"] or first_step, message=msg)
                    st.log(msg)
                    cmd = str(inp.get("command") or "").strip().split("\n")[0][:300]
                    st.console(f"$ {cmd}" if cmd else msg)
        elif ev.get("type") == "result":
            result = ev
        if time.time() - t0 > budget_min * 60:
            pr.kill()
            raise RuntimeError(f"Claude took more than {budget_min} min")
    pr.wait()
    stop.set()
    if not result or result.get("is_error"):
        sub = (result or {}).get("subtype", "no result")
        txt = str((result or {}).get("result", ""))[-600:]
        if re.search(r"usage limit|rate limit|limit reached|5-hour", txt, re.I):
            raise RuntimeError(f"CLAUDE_LIMIT: your Claude Pro limit was reached. Click Retry after it resets. ({txt[-200:]})")
        raise RuntimeError(f"Claude failed ({sub}): {txt}")
    print(f"Claude done: {result.get('num_turns')} turns, {result.get('duration_ms', 0) / 60000:.1f} min", flush=True)
    st.log(f"Claude done: {result.get('num_turns')} actions in {result.get('duration_ms', 0) / 60000:.1f} min")
    return result


def stage_storyboard(d, st, job, slug, folder):
    raw = os.path.join(REPO, "public", "videos", slug, "raw")
    prep = d.find("prep", folder)
    if not prep:
        raise RuntimeError("No prep results in Drive (jobs/<slug>/prep). Run the prep first.")
    post = d.find("post", folder, folder=True)
    if post:  # Omni / background done on Kaggle: edit.mp4 is final length, swapped, graded
        with st.lock:  # takes + cut were done before Omni: not part of this run (keeps the remaining time right)
            for x in st.st["steps"]:
                if x["id"] in ("retakes", "cut"):
                    x["state"] = "skipped"
        fetch_folder(d, prep, raw, st, "fetch", skip=("preview-720p.mp4", "edit.mp4", "segments.json", "meta.json"))
        fetch_folder(d, post, raw, st, "fetch", skip=("compare-background.mp4", "background_clean.png", "preview-720p.mp4"))
        cut = d.find("cut", folder, folder=True)
        if cut:
            # removals.json chosen in the cut stage; segments.json comes from post/ (the cut Kaggle actually joined)
            fetch_folder(d, cut, raw, st, "fetch", skip=("edit_cut.mp4", "segments.json"))
    else:
        fetch_folder(d, prep, raw, st, "fetch", skip=("preview-720p.mp4",))
    st.finish_step("fetch")
    os.makedirs(OUT, exist_ok=True)
    ctx = job.get("options", {}).get("context", "")
    script = job.get("options", {}).get("script", "")
    prompt = open(os.path.join(HERE, "prompts", "storyboard.md"), encoding="utf8").read() \
        .replace("{SLUG}", slug).replace("{CONTEXT}", ctx or "(none)").replace("{SCRIPT}", script or "(none)")
    if post:
        prompt = POST_NOTE.replace("{SLUG}", slug) + prompt
    anim = (st.st.get("cut") or {}).get("anim") or []
    if post and anim:
        prompt += ANIM_NOTE.replace("{RANGES}", ", ".join(f"{a:.2f}-{b:.2f} s" for a, b in anim))
    run_claude(prompt, st, "captions" if post else "retakes", budget_min=90)
    more_animations(st, slug, "storyboard")
    if ensure_cover(slug, anim):
        st.log("call-to-action parts: solid full-screen cover added (the old look is never seen)")
    _publish_storyboard(d, st, folder, raw)


def _publish_storyboard(d, st, folder, raw):
    need = [os.path.join(OUT, "storyboard.png"), os.path.join(OUT, "storyboard.md")]
    missing = [p for p in need if not os.path.exists(p)]
    if missing:
        raise RuntimeError(f"Claude finished without {', '.join(map(os.path.basename, missing))}")
    tar = os.path.join(OUT, "state.tar.gz")
    with tarfile.open(tar, "w:gz") as t:
        for p in changed_files():
            t.add(os.path.join(REPO, p), arcname=p)
    sb = d.folder("storyboard", folder)
    files = need + [tar] + [p for p in (os.path.join(raw, "edit.mp4"), os.path.join(raw, "segments.json"),
                                        os.path.join(raw, "removals.json")) if os.path.exists(p)]
    for extra in ("storyboard-preview.mp4",):
        if os.path.exists(os.path.join(OUT, extra)):
            files.append(os.path.join(OUT, extra))
    upload_files(d, files, sb, st, "upload")
    st.st["storyboard"] = {"folder_id": sb, "png": d.find("storyboard.png", sb), "md": d.find("storyboard.md", sb)}
    st.st.pop("revising", None)
    st.done(state="waiting", message="Storyboard ready: Accept or write your notes")
    st.st["stage"] = "review"
    st.flush(force=True)
    st.verify()  # the new stage must really be on Drive before the run ends


LIMITS = {"cut": 30, "storyboard": 60, "final": 120, "revise": 60}  # minutes per stage (watchdog)


LIVE = os.path.join(REPO, "platform-out", "live")
LIVE_NOTE = """

LIVE VIEW (the user watches your work on the website while you work): every time you render a still of a graphic,
animation or moment (and the storyboard image), ALSO copy it into `platform-out/live/` as a JPG about 540 px wide
(e.g. `ffmpeg -y -v error -i in.png -vf scale=540:-2 -q:v 3 platform-out/live/0039-cta-click.jpg`). Name it
`<mmss>-<short-english-label>.jpg` (time of the moment in the video, no transcript words). After a fix, overwrite it with the
same name so the user sees the new version. Do it as you go, not all at the end.
"""


def start_live(d, st, folder, stage):
    """Live view of Claude's work: every still Claude saves in platform-out/live/ (one per animation / moment) is sent to
    Drive within ~30 s and listed in status.json "live" -> the website shows them while Claude works."""
    shutil.rmtree(LIVE, ignore_errors=True)
    os.makedirs(LIVE, exist_ok=True)
    with st.lock:
        st.st["live"] = {"stage": stage, "items": []}
    sent = {}

    def loop():
        lf = None
        while True:
            time.sleep(30)
            try:
                for name in sorted(os.listdir(LIVE)):
                    p = os.path.join(LIVE, name)
                    if not name.lower().endswith((".png", ".jpg", ".jpeg")) or not os.path.isfile(p):
                        continue
                    m = os.path.getmtime(p)
                    if sent.get(name) == m or time.time() - m < 3:  # unchanged, or still being written
                        continue
                    lf = lf or d.folder(f"live-{stage}", folder)
                    old = d.find(name, lf)
                    fid = d.upload(p, lf, mime="image/png" if name.lower().endswith(".png") else "image/jpeg")
                    if old and old != fid:
                        d.req("PATCH", f"https://www.googleapis.com/drive/v3/files/{old}", params={"supportsAllDrives": "true"},
                              json={"trashed": True})
                    sent[name] = m
                    with st.lock:
                        items = [x for x in st.st["live"]["items"] if x["name"] != name]
                        items.append({"name": name, "id": fid, "at": now_iso()})
                        st.st["live"]["items"] = items[-40:]
                        st.dirty = True
            except Exception as e:  # noqa: BLE001
                print(f"live view: {e}", flush=True)

    threading.Thread(target=loop, daemon=True).start()


def kill_all():
    """Watchdog: stop claude / render children too, then exit (the GitHub job fails at once)."""
    subprocess.run(["pkill", "-f", "claude -p"], check=False)
    subprocess.run(["pkill", "-f", "render-chunks.mjs"], check=False)
    os._exit(3)


POST_NOTE = """IMPORTANT, this job already has its FINAL CUT: the takes were chosen earlier and Omni Flash and/or the background
swap were applied on a GPU. `public/videos/{SLUG}/raw/edit.mp4` is final length, graded, -14 LUFS, and
`segments.json` + `removals.json` describe that cut. SKIP steps 1 and 2 below (do not re-cut, do not re-grade, do not
touch edit.mp4): start at step 3 (captions, timed with phrases.json + segments.json). meta.json `backgroundSwapped` /
`omniFlash` say what was done.

"""

ANIM_NOTE = """

MANDATORY, calls to action: these parts of edit.mp4 (seconds, edit.mp4 timeline) are a call to action ("دخل الرابط",
click the link, the button...): {RANGES}. Omni Flash could not change them, so the footage there still shows the
user's OLD look. Cover EACH range ENTIRELY: put it in edit.json `coverRanges` ({startMs, endMs}, exactly these times: a solid
full-screen cover with no fade) AND put ONE full-screen overlay on top for exactly the same times (FULL_SCREEN_TYPES in
src/brand/types.ts, e.g. a `momentShot` with a `cursor` that clicks a link/button, with `"instant": true` so it does not
fade in), so the video goes straight back to the user on the next word. The storyboard still for this scene must be
taken INSIDE the range (it is short): never show the old look. The voice and
the captions keep playing over it. Show it in the storyboard as its own scene.
"""


def restore_state(d, folder, sb):
    """Extract the storyboard state, then the final's state on top when it is newer (changes asked after the final
    start from the FINAL version, not from the storyboard)."""
    with tarfile.open(os.path.join(OUT, "state.tar.gz")) as t:
        t.extractall(REPO, filter="data")
    fin = d.find("final", folder, folder=True)
    fs = fin and d.find("final-state.tar.gz", fin)
    if not fs:
        return False
    mt = lambda fid: d.req("GET", f"https://www.googleapis.com/drive/v3/files/{fid}",  # noqa: E731
                           params={"fields": "modifiedTime", "supportsAllDrives": "true"}).json()["modifiedTime"]
    if mt(fs) <= mt(d.find("state.tar.gz", sb)):
        return False
    p = os.path.join(OUT, "final-state.tar.gz")
    d.download(fs, p)
    with tarfile.open(p) as t:
        t.extractall(REPO, filter="data")
    return True


MIN_EVERY_S = 6.0  # the user wants MANY animations: at least one graphic / moment every ~6 s


def animation_gap(slug):
    """(number of graphics, number wanted) from edit.json; graphics = overlays (cards, moments, chips...)."""
    p = os.path.join(REPO, "src", "videos", slug, "edit.json")
    if not os.path.exists(p):
        return 0, 0
    spec = json.load(open(p, encoding="utf8"))
    n = len([o for o in spec.get("overlays", []) if o.get("type") != "clip"])
    return n, int(spec.get("durationMs", 0) / 1000 / MIN_EVERY_S)


def more_animations(st, slug, step):
    """Platform check: too few animations -> Claude adds more (one round)."""
    n, want = animation_gap(slug)
    st.log(f"animations: {n} graphics/moments (wanted >= {want})")
    if n >= want:
        return
    run_claude(MORE_ANIM.replace("{SLUG}", slug).replace("{N}", str(n)).replace("{WANT}", str(want)), st, step, budget_min=40)
    st.log(f"animations after the extra round: {animation_gap(slug)[0]}")


MORE_ANIM = """You are running UNATTENDED on a GitHub Actions runner (job `{SLUG}`; same rules as before: no Drive tools, never
print transcript text, do not edit platform/, .github/, .claude/). The platform counted only {N} graphics/moments in
src/videos/{SLUG}/edit.json; the user wants AT LEAST {WANT} (one every ~6 s), creative and varied, in the Purple Room
style (skill §6, §8, §11). Add them where they help the story most (every key word, number, tool, step, contrast, the
hook, the CTA): mix full-screen moments (momentShot with cursor/highlights/chips, momentFlow, momentCounter, momentCode,
momentBlocks, momentSlider) and under-chin cards (comment, pinnedReply, gapBars, chapterChip, fileStack, progressCard,
creditRows), plus B&W beats and push-ins on emphasis. Never the same type twice in a row. Keep edit.json `coverRanges`.
If edit.json already has sound effects (`sfx`), give the new graphics their soft SFX too (skill §8).
Then `npx tsc --noEmit`, `python3 scripts/check_face.py {SLUG}` must PASS, and LOOK at a still of each new graphic.
If `platform-out/storyboard.png` exists, make it again (same rules: one panel per scene) and add the new graphics to the
scene list in `platform-out/storyboard.md`. Finish with a 2-line summary."""


def stage_revise(d, st, job, slug, folder):
    """The user's notes ("Envoyer mes modifications"): Claude applies them on the reviewed edit and makes a NEW storyboard
    (no final render). The final stage then starts from this revised state."""
    raw = os.path.join(REPO, "public", "videos", slug, "raw")
    prep, sb = d.find("prep", folder), d.find("storyboard", folder)
    if not (prep and sb):
        raise RuntimeError("Missing prep or storyboard folder in Drive.")
    fetch_folder(d, prep, raw, st, "fetch", skip=("preview-720p.mp4", "edit.mp4", "segments.json", "removals.json"))
    fetch_folder(d, sb, OUT, st, "fetch")
    for f in ("edit.mp4", "segments.json", "removals.json"):
        if os.path.exists(os.path.join(OUT, f)):
            shutil.move(os.path.join(OUT, f), os.path.join(raw, f))
    if restore_state(d, folder, sb):
        st.log("starting from the FINAL version (changes asked after the final)")
    st.finish_step("fetch")
    rid = d.find("revise.json", folder)
    notes = (json.loads(d.read_text(rid)).get("notes", "") if rid else "").strip()
    if not notes:
        raise RuntimeError("No notes to apply (revise.json is empty).")
    prompt = open(os.path.join(HERE, "prompts", "revise.md"), encoding="utf8").read().replace("{SLUG}", slug).replace("{NOTES}", notes)
    png = os.path.join(OUT, "storyboard.png")
    before = open(png, "rb").read() if os.path.exists(png) else b""
    run_claude(prompt, st, "notes", budget_min=60)
    more_animations(st, slug, "storyboard")
    if ensure_cover(slug, (st.st.get("cut") or {}).get("anim") or []):
        st.log("call-to-action parts: solid full-screen cover added (the old look is never seen)")
    if not os.path.exists(png) or open(png, "rb").read() == before:
        raise RuntimeError("Claude finished without a new storyboard.png")
    _publish_storyboard(d, st, folder, raw)


def ensure_cover(slug, anim):
    """The call-to-action parts (kept out of Omni, OLD look) must never be seen: write them as coverRanges in edit.json
    (solid full-screen cover, no fade; a full-screen moment plays on top). Returns True if edit.json changed."""
    p = os.path.join(REPO, "src", "videos", slug, "edit.json")
    if not anim or not os.path.exists(p):
        return False
    spec = json.load(open(p, encoding="utf8"))
    want = [{"startMs": int(round(a * 1000)), "endMs": int(round(b * 1000))} for a, b in anim]
    if spec.get("coverRanges") == want:
        return False
    spec["coverRanges"] = want
    json.dump(spec, open(p, "w", encoding="utf8"), ensure_ascii=False, indent=1)
    return True


def stage_recut(d, st, job, slug, folder):
    """Render the cut again from the takes ALREADY chosen (cut/segments.json): no new take choice. Used after a fix of
    the renderer (end of the last word, call-to-action parts kept out of Omni). Clips that do not change keep their names."""
    if d.find("post", folder, folder=True):
        raise RuntimeError("This job already went through Omni / post: rendering the cut again would no longer match it.")
    return stage_cut(d, st, job, slug, folder, reuse=True)


def stage_cut(d, st, job, slug, folder, reuse=False):
    """Claude picks the takes; colab_cut.py renders the ungraded cut (+ Omni clips); results -> Drive cut/."""
    raw = os.path.join(REPO, "public", "videos", slug, "raw")
    prep = d.find("prep", folder)
    if not prep:
        raise RuntimeError("No prep results in Drive (jobs/<slug>/prep).")
    fetch_folder(d, prep, raw, st, "fetch", skip=("preview-720p.mp4", "edit.mp4", "segments.json"))
    os.makedirs(OUT, exist_ok=True)
    opts = job.get("options", {})
    if reuse:
        cut0 = d.find("cut", folder, folder=True)
        sid0 = cut0 and d.find("segments.json", cut0)
        if not sid0:
            raise RuntimeError("No cut/segments.json in Drive: nothing to render again.")
        d.download(sid0, os.path.join(raw, "segments.json"))
        for name in ("removals.json", "cut-decisions.md"):
            fid = d.find(name, cut0)
            if fid:
                d.download(fid, os.path.join(raw if name.endswith(".json") else OUT, name))
        st.log("recut: same takes as before (cut/segments.json), rendered again")
    st.finish_step("fetch")
    if reuse:
        return _render_cut(d, st, job, slug, folder, raw, opts)
    prompt = open(os.path.join(HERE, "prompts", "cut.md"), encoding="utf8").read() \
        .replace("{SLUG}", slug).replace("{CONTEXT}", opts.get("context") or "(none)").replace("{SCRIPT}", opts.get("script") or "(none)")
    run_claude(prompt, st, "retakes", budget_min=45)
    seg = os.path.join(raw, "segments.json")
    if not os.path.exists(seg):
        raise RuntimeError("Claude finished without segments.json")
    # the platform checks Claude's choice itself (sentences cut in half, noise kept): one round to fix, else stop
    check = [sys.executable, "-I", os.path.join(REPO, "scripts", "darija", "check_cut.py"), os.path.join(raw, "phrases.json"), seg]
    for attempt in (1, 2):
        r = subprocess.run(check, capture_output=True, text=True)
        report = (r.stdout + r.stderr).strip()
        st.log("take check: " + report.splitlines()[-1] if report else "take check: no output")
        if r.returncode == 0:
            break
        if attempt == 2:
            raise RuntimeError("The take choice still has errors after a fix round (nothing was rendered):\n" + report[-2500:])
        st.update("retakes", message="Take check found problems: Claude is fixing them")
        fix = (f"You are fixing YOUR take choice for job `{slug}` (same rules as before, unattended; never print transcript text).\n"
               f"The platform's check `scripts/darija/check_cut.py` found these problems:\n\n{report}\n\n"
               f"Fix public/videos/{slug}/raw/removals.json, rebuild segments.json with build_cut.py (same command as before), "
               f"run check_cut.py until it prints 0 error(s), and update platform-out/cut-decisions.md. "
               f"Remember: the user's LAST complete take is the best by default.")
        run_claude(fix, st, "retakes", budget_min=20)
    return _render_cut(d, st, job, slug, folder, raw, opts)


def _render_cut(d, st, job, slug, folder, raw, opts):
    seg = os.path.join(raw, "segments.json")
    # colab_cut.py works on <root>/results/<slug>/ (in.mp4 + final_cut.json)
    root = "/tmp/ve-cut"
    res = os.path.join(root, "results", slug)
    os.makedirs(res, exist_ok=True)
    shutil.copy(os.path.join(raw, "in.mp4"), os.path.join(res, "in.mp4"))
    shutil.copy(seg, os.path.join(res, "final_cut.json"))
    n = len(json.load(open(seg)))
    st.update("cut", 0, None, "", message=f"Rendering {n} kept segments")
    cmd = [sys.executable, os.path.join(REPO, "local", "colab", "colab_cut.py"), "--slug", slug, "--root", root,
           "--work", "/tmp/ve-cut-work"]
    anim = []
    if opts.get("omni"):
        cmd += ["--omni", "--omni-max", "15"]
        # calls to action ("دخل الرابط"...): Omni refuses to generate them -> kept out of the Omni clips, covered by a
        # full-screen animation in the storyboard (the voice keeps playing)
        sys.path.insert(0, os.path.join(REPO, "scripts", "darija"))
        from cta_ranges import ranges as cta_ranges
        ph = json.load(open(os.path.join(raw, "phrases.json")))
        snapped = [[round(a * 30) / 30, round(b * 30) / 30] for a, b in json.load(open(seg))]
        anim = cta_ranges(ph["phrases"] if isinstance(ph, dict) else ph, snapped)
        if anim:
            json.dump(anim, open(os.path.join(res, "omni_skip.json"), "w"))
            cmd += ["--omni-skip", os.path.join(res, "omni_skip.json")]
            st.log(f"{len(anim)} call-to-action part(s) kept out of Omni (a full-screen animation will cover them): "
                   + ", ".join(f"{a:.1f}-{b:.1f}s" for a, b in anim))
    subprocess.run(cmd, check=True)
    st.finish_step("cut")
    cutf = d.folder("cut", folder)
    files = [os.path.join(res, "edit_cut.mp4"), os.path.join(res, "segments.json"), os.path.join(raw, "removals.json")]
    files += [p for p in (os.path.join(OUT, "cut-decisions.md"),) if os.path.exists(p)]
    clips = sorted(glob.glob(os.path.join(res, "omni", "to_omni", "*.mp4")))
    total = sum(os.path.getsize(p) for p in files + clips)
    sent = 0
    st.update("upload", 0, total, "bytes")
    for p in files:
        d.upload(p, cutf, on_progress=lambda a, b, s0=sent: st.update("upload", s0 + a, total, "bytes"))
        sent += os.path.getsize(p)
    info = {"folder_id": cutf, "decisions": d.find("cut-decisions.md", cutf)}
    if opts.get("omni"):
        om = d.folder("omni", cutf)
        d.upload(os.path.join(res, "omni", "omni_plan.json"), om)
        to = d.folder("to_omni", om)
        names = {os.path.basename(p) for p in clips}
        for f in d.children(to):  # a redone cut: old clips that are not in the new plan go to the Drive trash
            if f["name"] not in names:
                d.req("PATCH", f"https://www.googleapis.com/drive/v3/files/{f['id']}", params={"supportsAllDrives": "true"},
                      json={"trashed": True})
        for p in clips:
            d.upload(p, to, on_progress=lambda a, b, s0=sent: st.update("upload", s0 + a, total, "bytes"))
            sent += os.path.getsize(p)
        keep = sorted(glob.glob(os.path.join(res, "omni", "keep", "*.mp4")))
        if keep or d.find("keep", om, folder=True):
            kf = d.folder("keep", om)
            for f in d.children(kf):
                d.req("PATCH", f"https://www.googleapis.com/drive/v3/files/{f['id']}", params={"supportsAllDrives": "true"},
                      json={"trashed": True})
            for p in keep:
                d.upload(p, kf)
        info.update(omni_folder=om, to_omni=to, from_omni=d.folder("from_omni", om), clips=len(clips),
                    anim=[[a, b] for a, b in anim])
    need_bg = bool(opts.get("background")) and not opts.get("background_file_id")
    if need_bg or opts.get("omni"):  # a frame of the video: for the image AI (new look for Omni) and/or the new background
        from still_frame import extract  # the stillest, sharpest moment: hands at rest, no motion blur
        frame = os.path.join(res, "frame-video.jpg")
        t = extract(os.path.join(res, "edit_cut.mp4"), frame)
        st.log(f"frame for the new look / background: {t:.1f} s (the stillest moment)")
        info["frame"] = d.upload(frame, cutf, mime="image/jpeg")
        if need_bg:  # "Change background" without an image yet: a folder to drop it
            info.update(background_folder=d.folder("background", cutf), background_frame=info["frame"])
    st.finish_step("upload")
    st.st["cut"] = info
    if opts.get("omni") or need_bg:
        todo = []
        if opts.get("omni"):
            todo.append(f"{len(clips)} clips ready for Omni Flash (edit them, put the results in from_omni with the same names)")
        if need_bg:
            todo.append("a frame of your video is ready to make your new background (drop the image in cut/background)")
        st.done(state="waiting", message="Your turn: " + "; ".join(todo) + ", then click Continue")
        st.st["stage"] = "omni"
        st.flush(force=True)
        st.verify()  # the new stage must really be on Drive before the run ends
        return "omni"
    st.done(message="Cut done")
    return "post"


def run_kaggle_post(d, slug, folder):
    """Start the Kaggle post kernel (Omni join + background swap + grade) and wait. It writes status.json itself."""
    job = {"slug": slug, "job_folder_id": folder}
    sh([sys.executable, "platform/kaggle/make_kernel.py", "/tmp/kernel-post", json.dumps(job), "post"])
    if subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "kaggle_push.py"), "/tmp/kernel-post", folder]).returncode != 0:
        st0 = json.loads(d.read_text(d.find("status.json", folder)))
        raise RuntimeError(st0.get("error") or "Sending the notebook to Kaggle failed.")
    r = subprocess.run([sys.executable, os.path.join(HERE, "kaggle_wait.py"), "ve-post", folder, "post"], cwd=REPO)
    if r.returncode != 0:
        st = json.loads(d.read_text(d.find("status.json", folder)))
        raise RuntimeError("Kaggle (background / Omni) failed: " + str(st.get("error") or "see the log")[-2500:])


def stage_final(d, st, job, slug, folder):
    raw = os.path.join(REPO, "public", "videos", slug, "raw")
    prep, sb = d.find("prep", folder), d.find("storyboard", folder)
    if not (prep and sb):
        raise RuntimeError("Missing prep or storyboard folder in Drive.")
    fetch_folder(d, prep, raw, st, "fetch", skip=("preview-720p.mp4", "edit.mp4", "segments.json", "removals.json"))
    names = fetch_folder(d, sb, OUT, st, "fetch")
    for f in ("edit.mp4", "segments.json", "removals.json"):
        if os.path.exists(os.path.join(OUT, f)):
            shutil.move(os.path.join(OUT, f), os.path.join(raw, f))
    if restore_state(d, folder, sb):
        st.log("starting from the FINAL version (changes asked after the final)")
    st.finish_step("fetch")
    rid = d.find("review.json", folder)
    review = json.loads(d.read_text(rid)) if rid else {"accepted": True, "notes": ""}
    notes = review.get("notes", "").strip() or "(no notes: the user accepted the storyboard as is)"
    prompt = open(os.path.join(HERE, "prompts", "final.md"), encoding="utf8").read() \
        .replace("{SLUG}", slug).replace("{NOTES}", notes)
    run_claude(prompt, st, "notes", budget_min=90)
    more_animations(st, slug, "qa")
    if ensure_cover(slug, (st.st.get("cut") or {}).get("anim") or []):
        st.log("call-to-action parts: solid full-screen cover added (the old look is never seen)")
    del names

    # render with real frame progress (render-chunks prints "PROGRESS done/total frames")
    os.makedirs(os.path.join(REPO, "out"), exist_ok=True)
    raw_out = os.path.join(REPO, "out", f"{slug}-final.mp4")
    pr = subprocess.Popen(["node", "scripts/render-chunks.mjs", slug, raw_out, "0", "18"], cwd=REPO,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    tail = []
    st.update("render", 0, None, "frames", message="Bundling the video")
    for line in pr.stdout:
        m = re.match(r"PROGRESS (\d+)/(\d+) frames", line)
        if m:
            st.update("render", int(m.group(1)), int(m.group(2)), "frames", message=line.strip()[9:])
        elif line.startswith("PROGRESS audio"):
            st.update("render", message="Audio rendered, joining")
        tail = (tail + [line.rstrip()])[-40:]
        print(line, end="", flush=True)
        if "objectFit" not in line:
            st.console(line)
    if pr.wait() != 0:
        raise RuntimeError("Render failed:\n" + "\n".join(tail))
    st.finish_step("render")

    st.update("master", 0, 2, "files")
    final = os.path.join(OUT, f"{slug}.mp4")
    sh(["ffmpeg", "-v", "error", "-y", "-i", raw_out, "-c:v", "copy", "-af",
        "aresample=192000,alimiter=limit=0.82:attack=1:release=50:level=false,aresample=48000",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", final])
    st.update("master", 1, 2, "files")
    prev = os.path.join(OUT, f"{slug}-preview-720p.mp4")
    sh(["ffmpeg", "-v", "error", "-y", "-i", final, "-vf", "scale='if(gt(iw,ih),-2,720)':'if(gt(iw,ih),720,-2)'",
        "-c:v", "libx264", "-preset", "veryfast", "-b:v", "1500k", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", prev])
    st.finish_step("master")
    fin = d.folder("final", folder)
    ftar = os.path.join(OUT, "final-state.tar.gz")  # changes asked after the final start from this version
    with tarfile.open(ftar, "w:gz") as t:
        for p in changed_files():
            t.add(os.path.join(REPO, p), arcname=p)
    files = [final, prev, ftar] + glob.glob(os.path.join(REPO, "src", "videos", slug, "*.srt")) + \
        [p for p in (os.path.join(OUT, "report.md"),) if os.path.exists(p)]
    upload_files(d, files, fin, st, "upload")
    st.st["final"] = {"folder_id": fin, "video": d.find(f"{slug}.mp4", fin), "preview": d.find(os.path.basename(prev), fin)}
    st.done(message="Your video is ready")
    st.st["stage"] = "done"
    st.flush(force=True)
    st.verify()  # the new stage must really be on Drive before the run ends


def main():
    stage, folder = sys.argv[1], sys.argv[2]
    d = Drive.from_env()
    sid = d.find("status.json", folder)
    base = json.loads(d.read_text(sid)) if sid else {}
    job = base.get("job") or {}
    slug = base.get("slug") or job.get("slug")
    if not slug:
        raise SystemExit("status.json has no slug")
    opts = job.get("options", {})
    needs_post = bool(opts.get("omni") or opts.get("background"))

    def run_stage(name, fn, steps=None):
        b = json.loads(d.read_text(d.find("status.json", folder)))
        st = Status(d, folder, name, STAGES[steps or name], base=b, worker="github")
        st.start_machine_monitor()
        st.start_watchdog(stall_s=15 * 60, stage_max_s=LIMITS[steps or name] * 60, on_kill=kill_all)
        if name in ("storyboard", "final"):
            start_live(d, st, folder, steps or name)
        try:
            return fn(d, st, job, slug, folder)
        except BaseException as e:  # noqa: BLE001
            st.fail(str(e))
            raise

    if stage == "final":
        return run_stage("final", stage_final)
    if stage == "revise":  # shown as the storyboard stage on the website
        return run_stage("storyboard", stage_revise, steps="revise")
    if stage == "recut":
        if run_stage("cut", stage_recut) == "omni":
            return
        stage = "post"
    if stage == "storyboard" and needs_post and not d.find("post", folder, folder=True):
        if run_stage("cut", stage_cut) == "omni":
            return  # waits for the user's Omni Flash clips; the website's Continue starts stage "post"
        stage = "post"
    if stage == "post":
        try:
            run_kaggle_post(d, slug, folder)
        except BaseException as e:  # noqa: BLE001
            b = json.loads(d.read_text(d.find("status.json", folder)))
            if b.get("state") != "error":
                b.update(state="error", error=str(e)[-3000:], stage="post")
                d.write_text("status.json", folder, json.dumps(b, ensure_ascii=False, indent=1))
            raise
    run_stage("storyboard", stage_storyboard)


if __name__ == "__main__":
    main()
