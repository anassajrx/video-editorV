"""Push a Kaggle kernel folder; on failure write a CLEAR reason into the job's status.json (not just 'stopped').

  python3 platform/actions/kaggle_push.py <kernel dir> <job_folder_id>
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pylib"))

kdir, folder = sys.argv[1], sys.argv[2]
out = ""
for attempt in range(3):
    r = subprocess.run(["kaggle", "kernels", "push", "-p", kdir], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    print(out, flush=True)
    if r.returncode == 0 and "error" not in out.lower():
        sys.exit(0)
    if "session count" in out.lower() or "authentication" in out.lower() or "denied" in out.lower() or "401" in out or "403" in out:
        break  # a bad key does not get better by retrying
    time.sleep(20)
low = out.lower()
if "authentication" in low or "denied" in low or "401" in out or "403" in out:
    msg = ("Kaggle refused the API key saved in GitHub (it was replaced or expired on kaggle.com/settings). "
           "Fix: kaggle.com/settings -> API -> Generate New Token, put it in the GitHub secret KAGGLE_API_TOKEN, then click Retry.")
elif "session count" in low:
    msg = ("Kaggle already has 2 background GPU runs waiting or running on your account (its maximum), often old tries "
           "still in its waiting line. Fix: kaggle.com -> 'View Active Events' (bottom left) -> stop the old ve-prep / ve-post "
           "runs, then click Retry.")
elif "quota" in low or "limit" in low:
    msg = "Kaggle refused to start the notebook (GPU quota or limit reached): " + out[-400:]
else:
    msg = "Sending the notebook to Kaggle failed: " + out[-600:]
from drive import Drive  # noqa: E402
from status import now_iso  # noqa: E402
d = Drive.from_env()
fid = d.find("status.json", folder)
st = json.loads(d.read_text(fid)) if fid else {}
st.update({"state": "error", "error": msg, "heartbeat": now_iso()})
st["log"] = (st.get("log", []) + [{"t": now_iso(), "stage": st.get("stage"), "level": "error", "msg": msg[:300]}])[-60:]
d.write_text("status.json", folder, json.dumps(st, ensure_ascii=False, indent=1), fid=fid)
sys.exit(1)
