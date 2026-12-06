"""Job status file `status.json` in the job's Drive folder: what the website's progress bar reads every 3 s.

Every number in it is a real count (bytes, seconds of video, phrases, frames...). A background thread writes the
file at most every 3 s when something changed, and every 20 s otherwise (heartbeat: the website shows "stalled"
when the heartbeat is older than 2 min).
"""
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def machine_stats():
    """Real numbers of the machine doing the work (GPU via nvidia-smi, RAM, CPU load, disk)."""
    m = {"t": now_iso(), "cpus": os.cpu_count()}
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout.strip()
        if out:
            g = [x.strip() for x in out.splitlines()[0].split(",")]
            m["gpu"] = {"name": g[0], "util": int(g[1]), "mem_used_mb": int(g[2]), "mem_total_mb": int(g[3]), "temp_c": int(g[4])}
    except Exception:  # noqa: BLE001
        pass
    try:
        mi = dict(line.split(":", 1) for line in open("/proc/meminfo"))
        tot, avail = int(mi["MemTotal"].split()[0]), int(mi["MemAvailable"].split()[0])
        m["ram_used_gb"], m["ram_total_gb"] = round((tot - avail) / 1048576, 1), round(tot / 1048576, 1)
        m["load"] = round(os.getloadavg()[0], 2)
        du = shutil.disk_usage("/kaggle/working" if os.path.isdir("/kaggle/working") else "/")
        m["disk_used_gb"], m["disk_total_gb"] = round(du.used / 1e9, 1), round(du.total / 1e9, 1)
    except Exception:  # noqa: BLE001
        pass
    return m


class Status:
    def __init__(self, drive, job_folder, stage, steps, base=None, worker=""):
        """steps: list of (id, label, weight[, est_s]). est_s = typical seconds of the step (for the remaining-time estimate
        of steps without real counts, e.g. Claude's work). base: existing status dict to continue (keeps history)."""
        self.d, self.folder = drive, job_folder
        self.fid = drive.find("status.json", job_folder)
        st = dict(base or {})
        st.update({"stage": stage, "state": "running", "worker": worker, "error": None, "message": "",
                   "steps": [{"id": x[0], "label": x[1], "weight": x[2], "est_s": x[3] if len(x) > 3 else None, "state": "pending",
                              "done": None, "total": None, "unit": "", "started": None, "finished": None, "eta_s": None}
                             for x in steps],
                   "current": None, "percent": 0.0, "eta_s": None, "stage_eta_s": None, "stage_started": now_iso()})
        st.setdefault("history", [])
        st.setdefault("log", [])
        st.setdefault("console", [])
        st["machine"] = None
        if isinstance(st.get("kaggle"), dict):  # keep the notebook link, drop the queue state
            st["kaggle"] = {k: v for k, v in st["kaggle"].items() if k in ("kernel", "url")}
        run = os.environ.get("GITHUB_RUN_ID")
        if run:  # the website checks this run when the heartbeat stops (cancelled / crashed before writing)
            st["github"] = {"run_id": run, "url": f"https://github.com/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{run}",
                            "workflow": os.environ.get("GITHUB_WORKFLOW")}
        self.st, self.lock, self.dirty, self.last_write = st, threading.Lock(), True, 0.0
        # one write at a time, newest wins: a slow (or retried) older write must never land after a newer one
        self.wlock, self.seq, self.written = threading.Lock(), 0, 0
        self.last_activity, self.t_start = time.time(), time.time()
        self._t0 = {}
        self._stop = threading.Event()
        self.flush(force=True)
        threading.Thread(target=self._loop, daemon=True).start()

    # ---------- updates ----------
    def _step(self, sid):
        return next(s for s in self.st["steps"] if s["id"] == sid)

    def update(self, sid, done=None, total=None, unit=None, message=None):
        with self.lock:
            s = self._step(sid)
            for prev in self.st["steps"]:  # earlier running steps are finished once a later one starts
                if prev is s:
                    break
                if prev["state"] in ("pending", "running"):
                    prev["state"] = "done" if prev["state"] == "running" else "skipped"
                    prev["finished"] = prev["finished"] or now_iso()
            if s["state"] != "running":
                s["state"], s["started"] = "running", s["started"] or now_iso()
                self._t0[sid] = (time.time(), done or 0)
            if done is not None:
                s["done"] = done
            if total is not None:
                s["total"] = total
            if unit is not None:
                s["unit"] = unit
            if message is not None:
                self.st["message"] = message
            self.st["current"] = sid
            self.last_activity = time.time()
            self._recompute()
            self.dirty = True

    def log(self, line, level="info"):
        """One line in the job's journal (last 60 lines, shown on the website). Never put transcript text here."""
        line = str(line).rstrip()
        if not line:
            return
        with self.lock:
            self.st["log"] = (self.st.get("log", []) + [{"t": now_iso(), "stage": self.st.get("stage"), "level": level,
                                                         "msg": line[:300]}])[-60:]
            self.last_activity = time.time()
            self.dirty = True

    def console(self, line):
        """Raw output line (the 'notebook output' view on the website). Last 200 lines across stages."""
        line = str(line).rstrip("\n")
        if not line.strip():
            return
        with self.lock:
            c = self.st.setdefault("console", [])
            c.append({"t": now_iso(), "s": self.st.get("stage"), "m": line[:400]})
            self.last_activity = time.time()
            del c[:-200]
            self.dirty = True

    def start_machine_monitor(self, interval=10):
        """GPU / RAM / CPU / disk every `interval` s into status.machine."""
        def loop():
            while not self._stop.is_set():
                m = machine_stats()
                with self.lock:
                    self.st["machine"] = m
                    self.dirty = True
                self._stop.wait(interval)
        threading.Thread(target=loop, daemon=True).start()

    def start_watchdog(self, stall_s=600, stage_max_s=5400, on_kill=None):
        """Never run forever: no activity (progress / output line / journal) for stall_s, or the whole stage longer
        than stage_max_s -> the job is marked as failed with the reason, and the process stops (on_kill, default
        os._exit) so the machine is freed and the website shows Retry at once."""
        def loop():
            while not self._stop.wait(15):
                idle, total = time.time() - self.last_activity, time.time() - self.t_start
                step = self.st.get("current") or "-"
                label = next((s["label"] for s in self.st["steps"] if s["id"] == step), step)
                why = None
                if idle > stall_s:
                    why = f"Stuck: no progress in '{label}' for {idle / 60:.0f} min (limit {stall_s / 60:.0f} min). Stopped."
                elif total > stage_max_s:
                    why = f"Too long: the '{self.st.get('stage')}' stage ran {total / 60:.0f} min (limit {stage_max_s / 60:.0f} min). Stopped."
                if why:
                    print("WATCHDOG: " + why, flush=True)
                    self.fail(why)
                    (on_kill or (lambda: os._exit(3)))()
                    return
        threading.Thread(target=loop, daemon=True).start()

    def finish_step(self, sid):
        with self.lock:
            s = self._step(sid)
            s["state"], s["finished"] = "done", now_iso()
            if s["total"]:
                s["done"] = s["total"]
            self._recompute()
            self.dirty = True

    def _recompute(self):
        tot = sum(s["weight"] for s in self.st["steps"]) or 1
        acc = 0.0
        for s in self.st["steps"]:
            if s["state"] in ("done", "skipped"):
                acc += s["weight"]
            elif s["state"] == "running" and s["total"]:
                acc += s["weight"] * min(1.0, (s["done"] or 0) / s["total"])
        self.st["percent"] = round(100 * acc / tot, 1)
        # remaining time: measured rate when the step has real counts (bytes, frames), else its typical duration
        cur = self.st["current"]
        s = self._step(cur) if cur else None
        rem = None
        if s and s["state"] == "running":
            if s["total"] and cur in self._t0:
                t0, d0 = self._t0[cur]
                dt, dd = time.time() - t0, (s["done"] or 0) - d0
                if dt > 5 and dd > 0:
                    rem = round((s["total"] - s["done"]) * dt / dd)
            if rem is None and s.get("est_s"):
                t0 = self._t0.get(cur, (time.time(), 0))[0]
                rem = round(max(20, s["est_s"] - (time.time() - t0)))
        for x in self.st["steps"]:
            x["eta_s"] = rem if x is s else None
        self.st["eta_s"] = rem
        pend = [x for x in self.st["steps"] if x["state"] == "pending"]
        if rem is not None and all(x.get("est_s") for x in pend):
            self.st["stage_eta_s"] = rem + sum(x["est_s"] for x in pend)
        elif s is None and pend and all(x.get("est_s") for x in pend):
            self.st["stage_eta_s"] = sum(x["est_s"] for x in pend)
        else:
            self.st["stage_eta_s"] = None

    def done(self, next_stage=None, state="done", message=""):
        with self.lock:
            for s in self.st["steps"]:
                if s["state"] == "running":
                    s["state"], s["finished"] = "done", now_iso()
                elif s["state"] == "pending":
                    s["state"] = "skipped"
            self.st.update({"state": state, "message": message, "percent": 100.0, "eta_s": None, "stage_eta_s": None, "current": None})
            self.st["history"].append({"stage": self.st["stage"], "started": self.st.get("stage_started"), "finished": now_iso(),
                                       "state": state, "worker": self.st.get("worker")})
            if next_stage:
                self.st["next_stage"] = next_stage
        self.close()

    def fail(self, error):
        with self.lock:
            for s in self.st["steps"]:
                if s["state"] == "running":
                    s["state"] = "error"
            self.st.update({"state": "error", "error": str(error)[-4000:], "eta_s": None})
            self.st["log"] = (self.st.get("log", []) + [{"t": now_iso(), "stage": self.st.get("stage"), "level": "error",
                                                         "msg": str(error).strip().splitlines()[-1][:300] if str(error).strip() else "error"}])[-60:]
            self.st["history"].append({"stage": self.st["stage"], "started": self.st.get("stage_started"), "finished": now_iso(),
                                       "state": "error", "worker": self.st.get("worker")})
        self.close()

    # ---------- writing ----------
    def flush(self, force=False):
        with self.lock:
            self.st["heartbeat"] = now_iso()
            text = json.dumps(self.st, ensure_ascii=False, indent=1)
            self.dirty = False
            self.seq += 1
            seq = self.seq
        with self.wlock:
            if seq <= self.written:  # a newer snapshot is already on Drive
                return
            try:
                self.fid = self.d.write_text("status.json", self.folder, text, fid=self.fid)
                self.written, self.last_write = seq, time.time()
            except Exception as e:  # noqa: BLE001  a failed status write must never kill the job
                print(f"(status write failed: {str(e)[:200]})", flush=True)
                if force:
                    raise

    def _loop(self):
        n = 0
        while not self._stop.wait(1.0):
            n += 1
            if n % 15 == 0 and self.st.get("state") == "running":  # the countdown keeps moving between updates
                with self.lock:
                    self._recompute()
                    self.dirty = True
            age = time.time() - self.last_write
            if (self.dirty and age >= 3) or age >= 20:
                self.flush()

    def close(self):
        self._stop.set()
        self.flush(force=True)
        self.verify()

    def verify(self, tries=3):
        """Read status.json back: the end of a stage (done / error) must really be on Drive before the process exits."""
        for i in range(tries):
            try:
                got = json.loads(self.d.read_text(self.fid))
                with self.lock:
                    want = (self.st.get("stage"), self.st.get("state"))
                if (got.get("stage"), got.get("state")) == want:
                    return True
                print(f"(status on Drive is {got.get('stage')}/{got.get('state')}, expected {want[0]}/{want[1]}: writing again)", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"(status check failed: {str(e)[:200]})", flush=True)
            time.sleep(2 + 3 * i)
            self.flush()
        return False


def kaggle_skip_reason(base, kernel, stage):
    """For a Kaggle runner: why this run must NOT work (None = go).
    A manual 'Run All' in the Kaggle editor (interactive session) always runs. The queued background copy exits if
    GitHub abandoned it, if the stage was already done by a manual run, or if a manual run is working on it right now."""
    import os as _os
    if _os.environ.get("KAGGLE_KERNEL_RUN_TYPE", "").lower() == "interactive":
        return None
    base = base or {}
    if base.get("abandoned_kernel") == kernel:
        return "GitHub gave up on this run (it started too late)"
    if base.get("stage") == stage and base.get("state") == "done":
        return f"the {stage} stage was already done by a manual run"
    # an old queued copy that starts hours later: the job is already further (e.g. storyboard / final done)
    order = ["queued", "prep", "cut", "omni", "post", "storyboard", "review", "final", "done"]
    if stage in order and base.get("stage") in order and order.index(base["stage"]) > order.index(stage):
        return f"this job is already further ({base['stage']}): this {stage} run is an old queued copy"
    hb = base.get("heartbeat")
    if base.get("stage") == stage and base.get("state") == "running" and base.get("worker") == "kaggle-manual" and hb:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb.replace("Z", "+00:00"))).total_seconds()
        if age < 300:
            return "a manual run is working on it right now"
    return None


def kaggle_worker():
    import os as _os
    return "kaggle-manual" if _os.environ.get("KAGGLE_KERNEL_RUN_TYPE", "").lower() == "interactive" else "kaggle"
