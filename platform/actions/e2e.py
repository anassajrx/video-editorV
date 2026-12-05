"""End-to-end test of the whole platform, run by .github/workflows/ve-e2e.yml (no human, no website needed).

  python3 platform/actions/e2e.py setup  <source video Drive id> <options json>  -> prints job JSON
      uploads the video (+ a generated background image) into My Drive/video-editor/inbox/ like the user would,
      then creates the job folder + status.json exactly like the website's Run button.
  python3 platform/actions/e2e.py omni   <job_folder_id>   -> plays the user's Omni Flash part: every clip of
      cut/omni/to_omni is changed (visible tint) and saved into cut/omni/from_omni with the same name.
  python3 platform/actions/e2e.py accept <job_folder_id> [notes]  -> plays the user's Accept (review.json)
  python3 platform/actions/e2e.py verify <job_folder_id>   -> downloads the final video and checks it.
"""
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pylib"))
from drive import Drive  # noqa: E402
from status import now_iso  # noqa: E402

W = "/tmp/e2e"
os.makedirs(W, exist_ok=True)


def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {r.stderr[-1500:]}")
    return r.stdout


def root_folders(d):
    top = d.req("GET", "https://www.googleapis.com/drive/v3/files/root", params={"fields": "id"}).json()["id"]
    ve = d.folder("video-editor", top)
    return d.folder("inbox", ve), d.folder("jobs", ve)


def background_image(path, w, h):
    """A plain synthetic 'room' (wall, floor, window, shelf) as the new background: the test only needs an image."""
    vf = (f"color=c=0x2b2238:s={w}x{h}:d=1,"
          f"drawbox=x=0:y={int(h * .72)}:w={w}:h={h}:color=0x3d2f22:t=fill,"
          f"drawbox=x={int(w * .62)}:y={int(h * .12)}:w={int(w * .26)}:h={int(h * .38)}:color=0x9fb8d6:t=fill,"
          f"drawbox=x={int(w * .62)}:y={int(h * .12)}:w={int(w * .26)}:h={int(h * .38)}:color=0x1a1424:t=12,"
          f"drawbox=x={int(w * .06)}:y={int(h * .30)}:w={int(w * .30)}:h={int(h * .03)}:color=0x5a4330:t=fill,"
          f"drawbox=x={int(w * .08)}:y={int(h * .20)}:w={int(w * .05)}:h={int(h * .10)}:color=0x8b5cf6:t=fill,"
          f"drawbox=x={int(w * .16)}:y={int(h * .22)}:w={int(w * .04)}:h={int(h * .08)}:color=0xc4b5fd:t=fill,"
          "gblur=sigma=2")
    sh(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", vf, "-frames:v", "1", path])


def setup(d, src_id, opts):
    inbox, jobs = root_folders(d)
    m = d.meta(src_id)
    ext = os.path.splitext(m["name"])[1] or ".mp4"
    stamp = time.strftime("%m%d-%H%M")
    local = os.path.join(W, "video" + ext)
    print(f"downloading the source video ({int(m.get('size', 0)) / 1e6:.0f} MB)", flush=True)
    d.download(src_id, local)
    vid = d.upload(local, inbox, name=f"e2e-{stamp}{ext}")
    print(f"uploaded to My Drive/video-editor/inbox/e2e-{stamp}{ext}", flush=True)
    if opts.get("background"):
        info = json.loads(sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation",
                              "-of", "json", local]))["streams"][0]
        w, h = info["width"], info["height"]
        rot = abs(int(((info.get("side_data_list") or [{}])[0]).get("rotation", 0) or 0))
        if rot in (90, 270):
            w, h = h, w
        img = os.path.join(W, "background.png")
        background_image(img, w, h)
        opts["background_file_id"] = d.upload(img, inbox, name=f"e2e-background-{stamp}.png")
        opts.setdefault("background_has_me", False)
        print(f"background image {w}x{h} uploaded", flush=True)
    slug = f"e2e-{stamp}"
    folder = d.folder(slug, jobs)
    st = {"slug": slug, "video": {"id": vid, "name": f"e2e-{stamp}{ext}", "size": m.get("size")},
          "job": {"slug": slug, "video_file_id": vid, "options": opts}, "stage": "queued", "state": "waiting",
          "message": "Starting a Kaggle GPU", "percent": 0, "created": now_iso(), "heartbeat": now_iso(), "history": [],
          "e2e": True}
    d.write_text("status.json", folder, json.dumps(st, ensure_ascii=False, indent=1))
    print(json.dumps({"slug": slug, "job_folder_id": folder, "video_file_id": vid}))


def omni(d, folder):
    st = json.loads(d.read_text(d.find("status.json", folder)))
    c = st.get("cut") or {}
    if st.get("stage") != "omni" or not c.get("to_omni"):
        raise SystemExit(f"Job is not waiting for Omni clips (stage={st.get('stage')}, state={st.get('state')}).")
    clips = [f for f in d.children(c["to_omni"]) if f["name"].endswith(".mp4")]
    for f in clips:
        a, b = os.path.join(W, "in_" + f["name"]), os.path.join(W, f["name"])
        d.download(f["id"], a)
        # what Omni would give back: a changed picture, same length (audio dropped: the platform puts the voice back)
        sh(["ffmpeg", "-v", "error", "-y", "-i", a, "-an", "-vf", "colorbalance=rs=.12:gs=-.04:bs=-.10,eq=saturation=1.25",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", b])
        d.upload(b, c["from_omni"], name=f["name"])
        print(f"omni clip {f['name']} edited and uploaded", flush=True)
    print(f"{len(clips)} Omni clips done", flush=True)


def accept(d, folder, notes=""):
    st = json.loads(d.read_text(d.find("status.json", folder)))
    if st.get("stage") != "review":
        raise SystemExit(f"Job is not waiting for the review (stage={st.get('stage')}, state={st.get('state')}).")
    d.write_text("review.json", folder, json.dumps({"accepted": not notes.strip(), "notes": notes, "at": now_iso()}))
    st.update({"stage": "final", "state": "waiting", "message": "Accepted (e2e test)", "heartbeat": now_iso()})
    d.write_text("status.json", folder, json.dumps(st, ensure_ascii=False, indent=1))
    print("accepted", flush=True)


def verify(d, folder):
    st = json.loads(d.read_text(d.find("status.json", folder)))
    fin = st.get("final") or {}
    problems = []
    if st.get("stage") != "done" or st.get("state") != "done":
        problems.append(f"status is stage={st.get('stage')} state={st.get('state')} error={st.get('error')}")
    if not fin.get("video"):
        problems.append("no final video id in status.json")
    else:
        out = os.path.join(W, "final.mp4")
        d.download(fin["video"], out)
        p = json.loads(sh(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                           "stream=codec_type,width,height,nb_read_frames,r_frame_rate:format=duration", "-of", "json", out]))
        v = next(s for s in p["streams"] if s["codec_type"] == "video")
        has_a = any(s["codec_type"] == "audio" for s in p["streams"])
        eb = subprocess.run(["ffmpeg", "-hide_banner", "-i", out, "-af", "ebur128=peak=true", "-f", "null", "-"],
                            capture_output=True, text=True).stderr
        lufs = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", eb)[-1])
        peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", eb)[-1])
        print(f"final: {v['width']}x{v['height']}, {v['nb_read_frames']} frames, {float(p['format']['duration']):.1f}s, "
              f"audio={'yes' if has_a else 'NO'}, {lufs:.1f} LUFS, peak {peak:.1f} dBTP", flush=True)
        if not has_a:
            problems.append("final video has no audio")
        if abs(lufs + 14) > 1.0:
            problems.append(f"loudness {lufs:.1f} LUFS (want -14)")
        if peak > -0.5:
            problems.append(f"peak {peak:.1f} dBTP (want <= -1)")
    for name in ("history",):
        for h in st.get(name, []):
            print(f"  {h.get('stage')}: {h.get('started')} -> {h.get('finished')} {h.get('state')}", flush=True)
    if problems:
        raise SystemExit("E2E FAILED: " + "; ".join(problems))
    print("E2E PASSED", flush=True)


if __name__ == "__main__":
    dr = Drive.from_env()
    cmd = sys.argv[1]
    if cmd == "setup":
        setup(dr, sys.argv[2], json.loads(sys.argv[3]))
    elif cmd == "omni":
        omni(dr, sys.argv[2])
    elif cmd == "accept":
        accept(dr, sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    elif cmd == "verify":
        verify(dr, sys.argv[2])
    else:
        sys.exit(__doc__)
