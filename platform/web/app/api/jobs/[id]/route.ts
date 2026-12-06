import { NextResponse } from "next/server";
import { guard } from "@/lib/auth";
import { fileIdFromLink, list, meta, patchStatus, readStatus, trash, writeText } from "@/lib/drive";
import { dispatch, runState } from "@/lib/github";

export const dynamic = "force-dynamic";
type Ctx = { params: Promise<{ id: string }> };

export async function GET(_: Request, { params }: Ctx) {
  const no = await guard(); if (no) return no;
  const { id } = await params;
  try {
    const st = (await readStatus(id)) as Record<string, any> | null;
    if (!st) return NextResponse.json({ error: "No status yet" }, { status: 404 });
    return NextResponse.json(await watchdog(id, st));
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 500 });
  }
}

// Never stay frozen: when a job that should be moving has sent no news for 3 min, ask GitHub what its run is doing.
// A run that ended (cancelled, failed, timed out) without writing its own error -> the job shows that error + Retry.
async function watchdog(id: string, st: Record<string, any>) {
  const active = (st.state === "running" || st.state === "waiting") && !["omni", "review", "done"].includes(st.stage);
  const age = (Date.now() - Date.parse(st.heartbeat || st.created || 0)) / 1000;
  if (!active || age < 180) return st;
  const run = st.github?.run_id ? await runState(String(st.github.run_id)).catch(() => null) : null;
  let error: string | null = null;
  if (run && run.status === "completed") {
    error = `The GitHub run stopped (${run.conclusion}) before it could report. Click Retry. Details: ${run.url}`;
  } else if (st.state === "running" && age > 720) {
    error = `No news from the machine for ${Math.round(age / 60)} min while it was working (it crashed or was stopped). Click Retry.`;
  } else if (!st.github?.run_id && age > 600) {
    error = "No GitHub run picked up this job in 10 min (the start may have failed). Click Retry.";
  }
  if (!error) return st;
  return patchStatus(id, { state: "error", error, message: "Stopped" });
}

// actions: review {accepted, notes} (-> final) | revise {notes} (-> new storyboard) | retry
export async function POST(req: Request, { params }: Ctx) {
  const no = await guard(); if (no) return no;
  const { id } = await params;
  const b = await req.json();
  try {
    const st = (await readStatus(id)) as Record<string, any> | null;
    if (!st) return NextResponse.json({ error: "Unknown job" }, { status: 404 });
    if (b.action === "review") {
      const notes = String(b.notes || "").slice(0, 20000);
      await writeText("review.json", id, JSON.stringify({ accepted: !notes.trim(), notes, at: new Date().toISOString() }, null, 1));
      await patchStatus(id, { github: null, dispatched: new Date().toISOString(), abandoned_kernel: null,  stage: "final", state: "waiting", message: notes.trim() ? "Notes sent: Claude starts the final edit" : "Accepted: Claude starts the final edit", error: null, percent: 0 });
      await dispatch("ve-claude.yml", { stage: "final", job_folder_id: id });
      return NextResponse.json({ ok: true });
    }
    if (b.action === "revise") {  // notes -> Claude applies them and makes a NEW storyboard (review again)
      const notes = String(b.notes || "").slice(0, 20000);
      if (!notes.trim()) return NextResponse.json({ error: "Écris tes modifications d'abord" }, { status: 400 });
      await writeText("revise.json", id, JSON.stringify({ notes, at: new Date().toISOString() }, null, 1));
      await patchStatus(id, { github: null, dispatched: new Date().toISOString(), abandoned_kernel: null, stage: "storyboard", state: "waiting", revising: true, message: "Notes sent: Claude applies them and makes a new storyboard", error: null, percent: 0 });
      await dispatch("ve-claude.yml", { stage: "revise", job_folder_id: id });
      return NextResponse.json({ ok: true });
    }
    if (b.action === "delete") {  // the job folder goes to the Drive trash (30 days to restore)
      if (st.state === "running") return NextResponse.json({ error: "A machine is working on it: wait for the end or an error" }, { status: 409 });
      await trash(id);
      return NextResponse.json({ ok: true });
    }
    if (b.action === "continue") {  // after the user's part: Omni Flash clips and/or the background image
      const job = (st.job || {}) as { options?: Record<string, unknown> };
      const opts = { ...(job.options || {}) };
      const cut = (st.cut || {}) as { background_folder?: string };
      if (opts.background && !opts.background_file_id) {
        // the image: a link pasted on the page, else the newest image dropped in cut/background
        let bid = b.background_image ? fileIdFromLink(String(b.background_image)) : null;
        if (bid) {
          const bm = await meta(bid);
          if (!bm.mimeType.startsWith("image/")) return NextResponse.json({ error: `Ce lien n'est pas une image (${bm.mimeType})` }, { status: 400 });
        } else if (cut.background_folder) {
          const imgs = await list(`'${cut.background_folder}' in parents and mimeType contains 'image/' and trashed = false`, "files(id,name)", "modifiedTime desc", 5);
          bid = imgs[0]?.id || null;
        }
        if (!bid) return NextResponse.json({ error: "Aucune image de fond : dépose-la dans le dossier « Dépose ton fond ici » (ou colle son lien), puis Continuer." }, { status: 400 });
        opts.background_file_id = bid;
        if (typeof b.background_has_me === "boolean") opts.background_has_me = b.background_has_me;
      }
      await patchStatus(id, { job: { ...job, options: opts }, github: null, dispatched: new Date().toISOString(), abandoned_kernel: null,  stage: "post", state: "waiting", error: null, message: "Starting a Kaggle GPU for Omni / background", percent: 0 });
      await dispatch("ve-claude.yml", { stage: "post", job_folder_id: id });
      return NextResponse.json({ ok: true });
    }
    if (b.action === "retry") {
      const stage = String(st.stage || "prep");
      await patchStatus(id, { github: null, dispatched: new Date().toISOString(), abandoned_kernel: null,  state: "waiting", error: null, message: "Retrying…" });
      if (stage === "prep" || stage === "queued") {
        const job = st.job || {};
        await dispatch("ve-prep.yml", { video_file_id: String(job.video_file_id || st.video?.id || ""), slug: String(st.slug || ""), job_folder_id: id, options: "{}" });
      } else {
        const next = stage === "final" ? "final" : stage === "post" || stage === "omni" ? "post" : st.revising ? "revise" : "storyboard";
        await dispatch("ve-claude.yml", { stage: next, job_folder_id: id });
      }
      return NextResponse.json({ ok: true });
    }
    return NextResponse.json({ error: "Unknown action" }, { status: 400 });
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 500 });
  }
}
