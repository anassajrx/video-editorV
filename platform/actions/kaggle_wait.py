"""Wait for a Kaggle kernel and keep the job's status.json honest while Kaggle has not started it yet.

  python3 platform/actions/kaggle_wait.py <kernel: ve-prep|ve-post> <job_folder_id> <stage: prep|post>

Kaggle puts GPU jobs in a waiting line (seen: 4 min to 3 h 48). Nothing on the Kaggle machine can write progress
before it starts, so this script (on the GitHub runner) writes the REAL Kaggle state every 20 s:
  status.kaggle = {kernel, status: queued|running|complete|error, since, checked}
and a message with the real waiting time. Once the kernel runs, the Kaggle runner owns status.json (its steps).
On error it downloads the kernel's own log and puts its last lines into status.json, so the website shows the
real cause. Exit code 0 = complete, 1 = error.
"""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pylib"))
from drive import Drive  # noqa: E402
from status import now_iso  # noqa: E402

kernel, folder, stage = sys.argv[1], sys.argv[2], sys.argv[3]
QUEUE_MAX_MIN = float(os.environ.get("VE_KAGGLE_QUEUE_MAX_MIN", "60"))   # give up if Kaggle gives no GPU in that time
SILENT_MAX_MIN = 10                                                      # running but status.json not updated
RUN_MAX_MIN = {"prep": 100, "post": 190}.get(stage, 180)                  # a bit above the runners' own limits
user = os.environ["KAGGLE_USERNAME"]
d = Drive.from_env()
fid = d.find("status.json", folder)


def read():
    try:
        return json.loads(d.read_text(fid))
    except Exception:  # noqa: BLE001
        return {}


def write(st):
    st["heartbeat"] = now_iso()
    if os.environ.get("GITHUB_RUN_ID"):
        st["github"] = {"run_id": os.environ["GITHUB_RUN_ID"], "workflow": os.environ.get("GITHUB_WORKFLOW"),
                        "url": f"https://github.com/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{os.environ['GITHUB_RUN_ID']}"}
    d.write_text("status.json", folder, json.dumps(st, ensure_ascii=False, indent=1), fid=fid)


def note(st, msg, level="info"):
    st["log"] = (st.get("log", []) + [{"t": now_iso(), "stage": stage, "level": level, "msg": msg[:300]}])[-60:]
    st["console"] = (st.get("console", []) + [{"t": now_iso(), "s": stage, "m": msg[:400]}])[-200:]


def kernel_status():
    r = subprocess.run(["kaggle", "kernels", "status", f"{user}/{kernel}"], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip().lower()
    for k in ("queued", "running", "complete", "error", "cancel"):
        if k in out:
            return k
    return "unknown: " + out[-120:]


def kernel_log_tail(n=40):
    dst = f"/tmp/kout-{kernel}"
    subprocess.run(["kaggle", "kernels", "output", f"{user}/{kernel}", "-p", dst, "-o"], capture_output=True, text=True)
    lines = []
    for f in glob.glob(os.path.join(dst, "*.log")):
        try:
            raw = json.load(open(f))  # Kaggle logs are a JSON list of {"data": "...", "stream_name": ...}
            text = "".join(x.get("data", "") for x in raw)
        except Exception:  # noqa: BLE001
            text = open(f, errors="replace").read()
        lines += [x for x in text.splitlines() if x.strip() and not x.startswith("@@P ")]
    return lines[-n:]


since = datetime.now(timezone.utc)
last, last_write = None, 0.0
st = read()
st.pop("abandoned_kernel", None)
st.pop("worker", None)  # a fresh try: an older manual run must not count
st.update({"stage": stage, "state": "waiting", "kaggle": {"kernel": kernel, "status": "pushed", "since": now_iso(),
                                                         "url": f"https://www.kaggle.com/code/{user}/{kernel}"},
           "message": "Kaggle: notebook sent, waiting for a T4 GPU", "error": None})
note(st, f"Kaggle: {kernel} sent, waiting for a GPU")
write(st)
time.sleep(20)
while True:
    k = kernel_status()
    mins = (datetime.now(timezone.utc) - since).total_seconds() / 60
    cur = read()
    manual = cur.get("worker") == "kaggle-manual" and cur.get("stage") == stage
    if manual and cur.get("state") == "done":
        # done by hand in the Kaggle editor: go on now; the queued copy will exit at once if it ever starts
        cur["abandoned_kernel"] = kernel
        note(cur, "Done by the manual Kaggle run: moving on (the queued copy is cancelled)")
        write(cur)
        print(f"{kernel}: stage done by a manual Kaggle run", flush=True)
        sys.exit(0)
    if manual and cur.get("state") == "error":
        print(f"{kernel}: the manual Kaggle run failed", flush=True)
        sys.exit(1)
    if manual and cur.get("state") == "running":
        hb = cur.get("heartbeat")
        silent = (datetime.now(timezone.utc) - datetime.fromisoformat(hb.replace("Z", "+00:00"))).total_seconds() / 60 if hb else 0
        if silent > SILENT_MAX_MIN:
            cur.update({"state": "error", "error": f"The manual Kaggle run sent no news for {silent:.0f} min (session closed?). Click Retry."})
            note(cur, "Stopped: the manual Kaggle run went silent", "error")
            write(cur)
            sys.exit(1)
        print(f"{time.strftime('%H:%M:%S')} {kernel}: manual run in progress (queued copy: {k})", flush=True)
        last = "manual"
        time.sleep(20)
        continue
    print(f"{time.strftime('%H:%M:%S')} {kernel}: {k} ({mins:.0f} min)", flush=True)
    if k == "queued" and (k != last or time.time() - last_write > 20):
        st = read()
        if st.get("state") not in ("running",) or st.get("stage") != stage:
            st.update({"stage": stage, "state": "waiting",
                       "message": f"Kaggle: in the GPU waiting line for {mins:.0f} min (Kaggle decides when it starts)"})
            st.setdefault("kaggle", {}).update({"kernel": kernel, "status": "queued", "checked": now_iso()})
            if last != "queued":
                note(st, "Kaggle: queued (waiting for a free T4 GPU)")
            elif int(mins) % 5 == 0 and int(mins) != int(st.get("kaggle", {}).get("_noted", -1)):
                note(st, f"Kaggle: still queued ({mins:.0f} min)")
                st["kaggle"]["_noted"] = int(mins)
            write(st)
            last_write = time.time()
    elif k == "running" and last != "running":
        st = read()
        st.setdefault("kaggle", {}).update({"kernel": kernel, "status": "running", "started": now_iso(), "checked": now_iso()})
        if st.get("state") != "running":  # the runner hasn't written yet: say the GPU started
            st.update({"state": "running", "message": f"Kaggle: GPU started after {mins:.0f} min of waiting, loading…"})
        note(st, f"Kaggle: GPU started after {mins:.0f} min in the waiting line")
        st.setdefault("history", []).append({"stage": f"{stage} (Kaggle queue)", "started": st["kaggle"].get("since"),
                                             "finished": now_iso(), "state": "done", "worker": "kaggle-queue"})
        write(st)
    elif k == "running":  # the runner writes status.json; check it is alive and not over time
        st = read()
        started = st.get("kaggle", {}).get("started")
        hb = st.get("heartbeat")
        silent = (datetime.now(timezone.utc) - datetime.fromisoformat(hb.replace("Z", "+00:00"))).total_seconds() / 60 if hb else 0
        ran = (datetime.now(timezone.utc) - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds() / 60 if started else 0
        why = None
        if st.get("state") == "error":
            why = "the Kaggle runner reported an error"
        elif silent > SILENT_MAX_MIN:
            why = f"the Kaggle machine sent no news for {silent:.0f} min (limit {SILENT_MAX_MIN})"
        elif ran > RUN_MAX_MIN:
            why = f"the Kaggle run took {ran:.0f} min (limit {RUN_MAX_MIN})"
        if why:
            tail = kernel_log_tail()
            st = read()
            if st.get("state") != "error":
                st.update({"state": "error", "error": (f"Stopped: {why}.\n--- Kaggle log ---\n" + "\n".join(tail[-25:]))[-5000:]})
            st["abandoned_kernel"] = kernel
            note(st, f"Stopped: {why}", "error")
            write(st)
            print("\n".join(tail), flush=True)
            sys.exit(1)
    elif k == "complete":
        st = read()
        if st.get("state") == "error":
            sys.exit(1)
        sys.exit(0)
    elif k in ("error", "cancel"):
        tail = kernel_log_tail()
        st = read()
        st.setdefault("kaggle", {}).update({"status": k, "checked": now_iso()})
        detail = "\n".join(tail[-25:])
        if st.get("state") != "error":
            st.update({"state": "error", "error": f"Kaggle {kernel} stopped ({k}).\n{detail}"[-4000:]})
        else:
            st["error"] = (str(st.get("error") or "") + "\n\n--- Kaggle log ---\n" + detail)[-6000:]
        for line in tail[-8:]:
            note(st, "kaggle: " + line, "error")
        write(st)
        print("\n".join(tail), flush=True)
        sys.exit(1)
    last = k
    if k in ("queued", "pushed") and mins > QUEUE_MAX_MIN:
        st = read()
        st.update({"state": "error", "abandoned_kernel": kernel,
                   "error": f"Kaggle gave no GPU in {QUEUE_MAX_MIN:.0f} min (its free T4 waiting line is full). Nothing was lost: "
                            "click Retry later (Kaggle is usually faster at night), or close your other Kaggle GPU sessions."})
        note(st, f"Stopped waiting: no Kaggle GPU after {QUEUE_MAX_MIN:.0f} min", "error")
        write(st)
        sys.exit(1)
    time.sleep(20)
