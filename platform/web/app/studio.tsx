"use client";
import { useCallback, useEffect, useRef, useState } from "react";

type Vid = { id: string; name: string; size?: string; modifiedTime?: string };
type JobRow = { id: string; name: string; created?: string; stage?: string; state?: string; percent?: number; message?: string; heartbeat?: string };
type Step = { id: string; label: string; state: string; done: number | null; total: number | null; unit: string; eta_s?: number | null };
type Status = {
  slug?: string; stage?: string; state?: string; percent?: number; eta_s?: number | null; stage_eta_s?: number | null; message?: string; error?: string | null;
  heartbeat?: string; steps?: Step[]; current?: string | null; video?: { name?: string; id?: string };
  storyboard?: { folder_id?: string; png?: string; md?: string };
  live?: { stage?: string; items?: { name: string; id: string; at: string }[] }; final?: { folder_id?: string; video?: string; preview?: string };
  prep?: { orientation?: string; duration_s?: number }; history?: { stage: string; state: string }[];
  cut?: { folder_id?: string; decisions?: string; to_omni?: string; from_omni?: string; clips?: number; background_folder?: string; background_frame?: string; frame?: string };
  post?: { folder_id?: string; compare?: string | null };
  job?: { options?: { omni?: boolean; background?: boolean; background_file_id?: string | null; background_later?: boolean } };
  kaggle?: { kernel?: string; status?: string; since?: string; started?: string; checked?: string; url?: string };
  github?: { run_id?: string; url?: string; workflow?: string } | null;
  log?: { t: string; stage?: string; level?: string; msg: string }[];
};

function stagesFor(o?: { omni?: boolean; background?: boolean; background_file_id?: string | null; background_later?: boolean }): [string, string][] {
  const s: [string, string][] = [["prep", "Prep GPU"]];
  if (o?.omni || o?.background) s.push(["cut", "Choix des prises"]);
  const bgLater = !!o?.background && (!!o?.background_later || !o?.background_file_id);
  if (o?.omni || bgLater) s.push(["omni", o?.omni && bgLater ? "Omni + fond (toi)" : o?.omni ? "Omni Flash (toi)" : "Ton fond (toi)"]);
  if (o?.omni || o?.background) s.push(["post", o?.background ? "Fond (GPU)" : "Omni (GPU)"]);
  s.push(["storyboard", "Storyboard"], ["review", "Ta validation"], ["final", "Montage final"], ["done", "Terminé"]);
  return s;
}
const ALL: [string, string][] = stagesFor({ omni: true, background: true });

const fmtBytes = (n: number) => (n > 1e9 ? `${(n / 1e9).toFixed(2)} GB` : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} KB`);
const fmtSecs = (s: number) => (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
function count(s: Step) {
  if (s.total == null || s.done == null) return "";
  if (s.unit === "bytes") return `${fmtBytes(s.done)} / ${fmtBytes(s.total)}`;
  if (s.unit === "s") return `${fmtSecs(s.done)} / ${fmtSecs(s.total)}`;
  return `${Math.round(s.done)} / ${Math.round(s.total)} ${s.unit}`;
}
const ago = (iso?: string) => (iso ? (Date.now() - Date.parse(iso)) / 1000 : Infinity);

async function j<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { cache: "no-store", ...init });
  if (r.status === 401) { location.reload(); throw new Error("login"); }
  const b = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(b.error || `HTTP ${r.status}`);
  return b as T;
}

export default function Studio() {
  const [vids, setVids] = useState<Vid[]>([]);
  const [vidErr, setVidErr] = useState("");
  const [pick, setPick] = useState<string>("");
  const [link, setLink] = useState("");
  const [name, setName] = useState("");
  const [context, setContext] = useState("");
  const [script, setScript] = useState("");
  const [bg, setBg] = useState(false);
  const [bgLink, setBgLink] = useState("");
  const [hasMe, setHasMe] = useState(true);
  const [omni, setOmni] = useState(false);
  const [micOn, setMicOn] = useState(false);
  const [auds, setAuds] = useState<Vid[] | null>(null);
  const [mic, setMic] = useState("");
  const [micLink, setMicLink] = useState("");
  const [runErr, setRunErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [st, setSt] = useState<Status | null>(null);
  const [stErr, setStErr] = useState("");

  const loadJobs = useCallback(async () => {
    try {
      const r = await j<{ jobs: JobRow[] }>("/api/jobs");
      setJobs(r.jobs);
      setSel((s) => s ?? r.jobs[0]?.id ?? null);
    } catch { /* shown on next poll */ }
  }, []);

  useEffect(() => {
    j<{ files: Vid[] }>("/api/videos").then((r) => setVids(r.files)).catch((e) => setVidErr(String(e.message || e)));
    loadJobs();
    const t = setInterval(loadJobs, 15000);
    return () => clearInterval(t);
  }, [loadJobs]);

  // the progress bar: status.json every 3 s
  useEffect(() => {
    if (!sel) return;
    let alive = true;
    const tick = async () => {
      try { const s = await j<Status>(`/api/jobs/${sel}`); if (alive) { setSt(s); setStErr(""); } }
      catch (e) { if (alive) setStErr(String((e as Error).message)); }
    };
    setSt(null); tick();
    const t = setInterval(tick, 3000);
    return () => { alive = false; clearInterval(t); };
  }, [sel]);

  async function run() {
    setBusy(true); setRunErr("");
    try {
      const r = await j<{ id: string }>("/api/run", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video: link.trim() || pick, name, context, script, background: bg, background_image: bgLink, background_has_me: hasMe, omni, mic: micOn ? (micLink.trim() || mic) : "" }),
      });
      setSel(r.id); setLink(""); setScript(""); await loadJobs();
    } catch (e) { setRunErr(String((e as Error).message)); }
    setBusy(false);
  }

  return (
    <div className="wrap">
      <div className="top">
        <div className="brand">Video Studio<small>DARIJA · PURPLE ROOM</small></div>
        <button className="btn ghost" onClick={async () => { await fetch("/api/logout", { method: "POST" }); location.reload(); }}>Déconnexion</button>
      </div>
      <div className="grid">
        <div className="card">
          <h2>Nouvelle vidéo</h2>
          <label className="label">Tes vidéos récentes (Drive)</label>
          <div className="vids">
            {vids.map((v) => (
              <div key={v.id} className={`vid ${pick === v.id && !link ? "on" : ""}`} onClick={() => { setPick(v.id); setLink(""); }}>
                <span className="n">{v.name}</span>
                <span className="m">{v.size ? fmtBytes(Number(v.size)) : ""}</span>
              </div>
            ))}
            {!vids.length && <div className="vid"><span className="m">{vidErr || "Chargement…"}</span></div>}
          </div>
          <label className="label">…ou un lien Google Drive</label>
          <input className="input" placeholder="https://drive.google.com/file/d/…" value={link} onChange={(e) => setLink(e.target.value)} />
          <label className="label">Nom (optionnel)</label>
          <input className="input" placeholder="ex. cybersecurite-hook" value={name} onChange={(e) => setName(e.target.value)} />
          <label className="label">Contexte (mots du sujet, noms de technos…)</label>
          <input className="input" placeholder="cybersécurité, Python, Progma Academy" value={context} onChange={(e) => setContext(e.target.value)} />
          <label className="label">Script ou caption de référence (optionnel, prioritaire)</label>
          <textarea className="input" rows={4} value={script} onChange={(e) => setScript(e.target.value)} />
          <div style={{ marginTop: 10 }}>
            <label className="toggle"><input type="checkbox" checked={micOn} onChange={(e) => {
              setMicOn(e.target.checked);
              if (e.target.checked && !auds) j<{ files: Vid[] }>("/api/videos?kind=audio").then((r) => setAuds(r.files)).catch(() => setAuds([]));
            }} /> Son séparé (micro)<span className="soon">synchronisé automatiquement</span></label>
            {micOn && (
              <div style={{ paddingBottom: 8 }}>
                <div className="vids" style={{ maxHeight: 160 }}>
                  {(auds || []).map((a) => (
                    <div key={a.id} className={`vid ${mic === a.id && !micLink ? "on" : ""}`} onClick={() => { setMic(a.id); setMicLink(""); }}>
                      <span className="n">{a.name}</span>
                      <span className="m">{a.size ? fmtBytes(Number(a.size)) : ""}</span>
                    </div>
                  ))}
                  {auds && !auds.length && <div className="vid"><span className="m">Aucun fichier audio trouvé : colle le lien</span></div>}
                  {!auds && <div className="vid"><span className="m">Chargement…</span></div>}
                </div>
                <input className="input" placeholder="…ou le lien Drive du fichier audio (.wav, .m4a, .mp3)" value={micLink} onChange={(e) => setMicLink(e.target.value)} />
              </div>
            )}
            <label className="toggle"><input type="checkbox" checked={bg} onChange={(e) => setBg(e.target.checked)} /> Changer le fond<span className="soon">MatAnyone 2</span></label>
            {bg && (
              <div style={{ paddingBottom: 8 }}>
                <input className="input" placeholder="Lien de l'image (optionnel : sinon après la coupe, avec une image de ta vidéo)" value={bgLink} onChange={(e) => setBgLink(e.target.value)} />
                <label className="toggle" style={{ borderTop: 0 }}><input type="checkbox" checked={hasMe} onChange={(e) => setHasMe(e.target.checked)} /> Je suis dans cette image (je serai effacé)</label>
              </div>
            )}
            <label className="toggle"><input type="checkbox" checked={omni} onChange={(e) => setOmni(e.target.checked)} /> Omni Flash (tenue)<span className="soon">clips ≤ 15 s</span></label>
          </div>
          <button className="btn wide" disabled={busy || (!pick && !link.trim()) || (micOn && !mic && !micLink.trim())} onClick={run}>{busy ? "Lancement…" : "Run"}</button>
          {runErr && <div className="err">{runErr}</div>}
        </div>

        <div className="card">
          <h2>Projets</h2>
          <div className="jobs">
            {jobs.map((x) => (
              <div key={x.id} className={`job ${sel === x.id ? "on" : ""}`} onClick={() => setSel(x.id)}>
                <div><div className="n">{x.name}</div><div className="s">{label(x.stage, x.state)}</div></div>
                <div className={`bar ${x.state === "running" && !x.percent ? "indet" : ""}`}><i style={{ width: `${x.percent || 0}%` }} /></div>
                <div className="pct">{Math.round(x.percent || 0)}%</div>
              </div>
            ))}
            {!jobs.length && <div className="empty">Aucun projet. Choisis une vidéo et clique sur Run.</div>}
          </div>
          {sel && <Detail id={sel} st={st} err={stErr} />}
        </div>
      </div>
    </div>
  );
}

function label(stage?: string, state?: string) {
  if (state === "error") return "Erreur";
  if (stage === "review" || state === "waiting" && stage === "storyboard") return "En attente de ta validation";
  if (stage === "omni") return "À toi de jouer (Omni / fond)";
  if (stage === "done") return "Terminé";
  if (stage === "queued") return "En file d'attente";
  const n = ALL.find((s) => s[0] === stage)?.[1];
  return n ? `${n}${state === "waiting" ? " · en attente" : ""}` : stage || "…";
}

const LOOK_IMAGE_PROMPT = `Edit this photo. Keep it vertical 9:16 with the SAME framing, camera angle, lens and light direction.
The person's FACE must stay EXACTLY as it is: do not change, retouch, beautify, smooth, reshape or regenerate the face, skin, eyes, eyebrows, beard, hair, expression or head position in any way. Keep the same pose, hands, body shape and proportions.
Change ONLY these three things:
1. Clothes: a clean, well-fitted plain crew-neck sweater or t-shirt in a solid neutral color (black, charcoal or navy), no logo, no text.
2. Background: a minimalist modern studio: warm off-white / light beige walls, soft diffused light, a few green plants (a monstera and a small potted plant), clean and uncluttered, slight natural depth of field.
3. Chair: if a chair is visible, replace it with a modern black ergonomic office chair (mesh back, headrest) in the same position.
Photorealistic, natural colors, no extra people, no text, no watermark.`;

const LOOK_OMNI_PROMPT = `Use the reference image as the target look. Apply to this video the SAME clothes, the SAME background (minimalist studio with green plants) and the SAME ergonomic chair as in the reference image, identical and stable in every frame.
Do NOT change the person's face in any way: keep the face, expression, lip movements, eye movements, blinks, skin, beard and hair exactly as in the original video. No retouching, no face replacement, no re-animation of the face.
Keep the original framing, camera position, body movements, hand gestures and timing exactly: same length and same speed as the input video.
Only the clothes, the background and the chair change. No text, no logo, no extra objects or people.`;

// "Retirer le micro" option: the same prompts with the microphone removed too (the user's edits are kept per variant)
const MIC_IMAGE = `4. Microphone: remove the microphone completely (with its stand, arm and cable). Fill that area naturally with what would be behind it (the clothes, body and background), matching light and texture. The hands and body stay exactly as they are.`;
const MIC_OMNI = `Also remove the microphone completely (with its stand, arm and cable) in EVERY frame, exactly as in the reference image: rebuild what is behind it naturally, stable, with no flicker or leftover shape.`;
const withMic = (p: string, mic: boolean, omni: boolean) => !mic ? p : omni
  ? p.replace("Only the clothes, the background and the chair change.", MIC_OMNI + "\nOnly the clothes, the background and the chair change, and the microphone is removed.")
  : p.replace("Change ONLY these three things:", "Change ONLY these four things:").replace("\nPhotorealistic", "\n" + MIC_IMAGE + "\nPhotorealistic");

function PromptBox({ title, k, def }: { title: string; k: string; def: string }) {
  const [v, setV] = useState(def);
  const [ok, setOk] = useState("");
  useEffect(() => { let x: string | null = null; try { x = localStorage.getItem(k); } catch { /* private mode */ } setV(x || def); }, [k, def]);
  const save = (x: string) => { setV(x); try { localStorage.setItem(k, x); } catch { /* ignore */ } };
  return (
    <div className="prompt">
      <div className="row"><b>{title}</b>
        <button className="btn ghost" onClick={async () => { try { await navigator.clipboard.writeText(v); setOk("Copié ✓"); } catch { setOk("Sélectionne le texte et copie-le"); } setTimeout(() => setOk(""), 2500); }}>Copier</button>
        {v !== def && <button className="btn ghost" onClick={() => save(def)}>Texte d&apos;origine</button>}
        <span className="m">{ok}</span>
      </div>
      <textarea className="input" rows={7} value={v} onChange={(e) => save(e.target.value)} />
    </div>
  );
}

function Detail({ id, st, err }: { id: string; st: Status | null; err: string }) {
  const [notes, setNotes] = useState("");
  const [bgNow, setBgNow] = useState("");
  const [bgHasMe, setBgHasMe] = useState(false);
  const [noMic, setNoMic] = useState(false);
  useEffect(() => { try { setNoMic(localStorage.getItem("ve-remove-mic") === "1"); } catch { /* private mode */ } }, []);
  const toggleMic = (x: boolean) => { setNoMic(x); try { localStorage.setItem("ve-remove-mic", x ? "1" : "0"); } catch { /* ignore */ } };
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [md, setMd] = useState("");
  const mdFor = useRef("");

  useEffect(() => {
    const mid = st?.storyboard?.md;
    if (mid && mdFor.current !== mid) {
      mdFor.current = mid;
      fetch(`/api/text/${mid}`).then((r) => (r.ok ? r.text() : "")).then(setMd).catch(() => setMd(""));
    }
  }, [st?.storyboard?.md]);
  useEffect(() => { setNotes(""); setMsg(""); setMd(""); mdFor.current = ""; }, [id]);
  const [, tick] = useState(0);  // live timers (Kaggle queue, last news) refresh every second
  useEffect(() => { const t = setInterval(() => tick((x) => x + 1), 1000); return () => clearInterval(t); }, []);
  const logRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }, [st?.log?.length]);

  if (!st) return <div className="empty">{err || "Chargement…"}</div>;
  const stage = st.stage || "queued";
  const failed = st.state === "error";
  const stalled = st.state === "running" && ago(st.heartbeat) > 120;
  const STAGES = stagesFor(st.job?.options);
  const ORDER = ["queued", ...STAGES.map((x) => x[0])];
  const cur = ORDER.indexOf(stage);
  const reviewing = stage === "review";
  const running = st.state === "running";
  const curStep = st.steps?.find((s) => s.id === st.current);
  const queued = st.state === "waiting" && (st.kaggle?.status === "queued" || st.kaggle?.status === "pushed");
  const indet = (running && curStep && !curStep.total) || queued;
  const since = (iso?: string) => (iso ? fmtSecs(Math.max(0, ago(iso))) : "");

  async function act(body: object, ok: string) {
    setBusy(true); setMsg("");
    try {
      await j(`/api/jobs/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      setMsg(ok); setNotes("");
    } catch (e) { setMsg(String((e as Error).message)); }
    setBusy(false);
  }

  return (
    <div className="section">
      <div className="stages">
        {STAGES.map(([k, n]) => {
          const i = ORDER.indexOf(k);
          const cls = failed && k === stage ? "bad" : i < cur || stage === "done" ? "done" : k === stage ? "now" : "";
          return <span key={k} className={`chip ${cls}`}>{n}</span>;
        })}
      </div>
      <div className="head">
        <div>
          <h1>{st.slug}</h1>
          <div className="meta">
            {st.video?.name && <span>{st.video.name}</span>}
            {st.prep?.duration_s && <span>{fmtSecs(st.prep.duration_s)} après nettoyage</span>}
            {running && (st.stage_eta_s ?? st.eta_s) != null && <span>⏱ ≈ {fmtSecs(Math.max(10, (st.stage_eta_s ?? st.eta_s)! - ago(st.heartbeat)))} restantes{st.stage_eta_s == null ? " pour cette étape" : ""}</span>}
          </div>
        </div>
        <div className="big-pct">{Math.round(st.percent || 0)}%</div>
      </div>
      <div className={`bar big ${indet ? "indet" : ""}`} style={{ marginTop: 12 }}><i style={{ width: `${st.percent || 0}%` }} /></div>
      <div className="msg">{st.message}</div>
      {(st.kaggle?.url || st.github?.url) && (
        <div className="links">
          {st.kaggle?.url && <a href={st.kaggle.url} target="_blank" rel="noreferrer">Voir le notebook sur Kaggle ↗</a>}
          {st.github?.url && <a href={st.github.url} target="_blank" rel="noreferrer">Voir l'exécution sur GitHub ↗</a>}
        </div>
      )}

      {queued && (
        <div className="alert queue">
          <b>Kaggle : file d'attente GPU depuis {since(st.kaggle?.since)}</b>
          <div>Kaggle donne les GPU T4 gratuits à tour de rôle : l'attente peut aller de 1 minute à plusieurs heures, et
            rien ne tourne avant que Kaggle démarre la machine. Vérifié toutes les 20 s
            {st.kaggle?.checked ? ` (dernière vérification il y a ${since(st.kaggle.checked)})` : ""}. Si l'attente est longue, ferme
            tes autres sessions GPU sur kaggle.com/code (elles comptent dans ta limite).</div>
          {st.kaggle?.url && (
            <div className="manual">
              <b>Pressé ? Lance-le toi-même, sans file d'attente :</b>
              <ol>
                <li>Ouvre le notebook en mode édition : <a className="btn" href={`${st.kaggle.url}/edit`} target="_blank" rel="noreferrer">Lancer maintenant sur Kaggle ↗</a></li>
                <li>Panneau de droite : <b>Accelerator = GPU T4</b>, <b>Internet = On</b>, dans Input : <b>ve-secrets</b>.</li>
                <li>Clique <b>Run All</b> (▶▶). Le GPU démarre tout de suite.</li>
                <li>Garde l'onglet Kaggle ouvert jusqu'à la fin de cette étape. Ici, la progression réelle s'affiche ; la copie en file d'attente s'annule seule.</li>
              </ol>
            </div>
          )}
        </div>
      )}

      {stalled && <div className="alert stalled">Aucune nouvelle depuis {fmtSecs(ago(st.heartbeat))}. La machine est peut-être bloquée.
        <div style={{ marginTop: 8 }}><button className="btn ghost" disabled={busy} onClick={() => act({ action: "retry" }, "Relancé")}>Relancer cette étape</button></div></div>}
      {failed && <div className="alert">{st.error || "Erreur"}
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn" disabled={busy} onClick={() => act({ action: "retry" }, "Relancé")}>Retry</button>
        </div></div>}

      {!!st.steps?.length && (
        <div className="steps">
          {st.steps.map((s) => (
            <div key={s.id} className={`step ${s.state}`}>
              <span className="ic">{s.state === "done" ? "✓" : s.state === "error" ? "!" : ""}</span>
              <span>{s.label}</span>
              <span className="cnt">{count(s)}{s.state === "running" && running && s.eta_s != null ? ` · ≈ ${fmtSecs(Math.max(5, s.eta_s - ago(st.heartbeat)))} restantes` : ""}</span>
              {s.state === "running" && <div className="sub"><div className={`bar ${!s.total ? "indet" : ""}`}><i style={{ width: `${s.total ? Math.min(100, (100 * (s.done || 0)) / s.total) : 0}%` }} /></div></div>}
            </div>
          ))}
        </div>
      )}

      {!!st.live?.items?.length && (stage === "storyboard" || stage === "final" || stage === "review" || stage === "done") && (
        <div className="section">
          <h3>{running ? "🔴 En direct : ce que Claude prépare" : "Le travail de Claude"} <span className="m">({st.live.items.length} image{st.live.items.length > 1 ? "s" : ""}, la plus récente en premier)</span></h3>
          <div className="live-grid">
            {[...st.live.items].reverse().map((x) => (
              <a key={x.id} href={`https://drive.google.com/file/d/${x.id}/view`} target="_blank" rel="noreferrer" className="live-item">
                <img alt={x.name} src={`https://drive.google.com/thumbnail?id=${x.id}&sz=w400`} loading="lazy" />
                <span>{x.name.replace(/\.(jpe?g|png)$/i, "").replace(/^(\d\d)(\d\d)-/, "$1:$2 · ").replace(/-/g, " ")}</span>
              </a>
            ))}
          </div>
        </div>
      )}

      {!!st.log?.length && (
        <details className="journal" open={failed || queued || running}>
          <summary>Journal ({st.log.length})</summary>
          <div className="log" ref={logRef}>
            {st.log.map((l, i) => (
              <div key={i} className={`ll ${l.level || ""}`}>
                <span className="lt">{new Date(l.t).toLocaleTimeString("fr-FR")}</span>
                <span className="ls">{l.stage}</span>
                <span className="lm">{l.msg}</span>
              </div>
            ))}
          </div>
        </details>
      )}

      {stage === "omni" && (st.cut?.to_omni || st.cut?.background_folder) && (
        <div className="section">
          <h3>À toi de jouer</h3>
          {st.cut?.to_omni && (
            <label className="row" style={{ gap: 8, margin: "4px 0 10px" }}>
              <input type="checkbox" checked={noMic} onChange={(e) => toggleMic(e.target.checked)} />
              <span>🎙 Retirer le micro (si on le voit dans cette vidéo) : les deux prompts demandent aussi d&apos;enlever le micro</span>
            </label>
          )}
          {st.cut?.to_omni && (
            <div className="todo">
              <b>1. Ton nouveau look (image IA)</b>
              <ol>
                <li>Télécharge cette image de ta vidéo{st.cut.frame ? <> : <a href={`https://drive.google.com/file/d/${st.cut.frame}/view`} target="_blank" rel="noreferrer">🖼 Image de ta vidéo ↗</a></> : " (fais une capture du début de clip_01)"}.</li>
                <li>Donne-la à ton générateur d&apos;images avec le prompt 1 : il change tenue, fond et chaise, sans toucher ton visage.</li>
              </ol>
              {st.cut.frame && <img className="frame-img" alt="image de ta vidéo" src={`https://drive.google.com/thumbnail?id=${st.cut.frame}&sz=w800`} />}
              <PromptBox title="Prompt 1 : générateur d'images" k={noMic ? "ve-prompt-look-image-nomic" : "ve-prompt-look-image"} def={withMic(LOOK_IMAGE_PROMPT, noMic, false)} />
            </div>
          )}
          {st.cut?.to_omni && (
            <div className="todo">
              <b>2. Omni Flash : {st.cut.clips ?? ""} clips de 15 s max</b>
              <ol>
                <li>Ouvre <a href={`https://drive.google.com/drive/folders/${st.cut.to_omni}`} target="_blank" rel="noreferrer">📂 Clips à modifier ↗</a> et télécharge clip_01.mp4, clip_02.mp4…</li>
                <li>Dans Omni Flash, pour chaque clip : le clip + l&apos;image générée en référence + le prompt 2.</li>
                <li>Dépose chaque résultat dans {st.cut.from_omni ? <a href={`https://drive.google.com/drive/folders/${st.cut.from_omni}`} target="_blank" rel="noreferrer">📥 Dépose tes clips Omni ici ↗</a> : "from_omni"} avec le <b>même nom</b> (clip_01.mp4…). Un clip non modifié garde l&apos;original ; le son ne compte pas (ta vraie voix est remise).</li>
              </ol>
              <PromptBox title="Prompt 2 : Omni Flash (clip + image de référence)" k={noMic ? "ve-prompt-look-omni-nomic" : "ve-prompt-look-omni"} def={withMic(LOOK_OMNI_PROMPT, noMic, true)} />
            </div>
          )}
          {st.cut?.background_folder && (
            <div className="todo">
              <b>Nouveau fond</b>
              <ol>
                <li>Télécharge cette image de ta vidéo (même cadrage, 1080×1920) et utilise-la pour créer ton fond{st.cut.background_frame ? <> : <a href={`https://drive.google.com/file/d/${st.cut.background_frame}/view`} target="_blank" rel="noreferrer">🖼 Image de ta vidéo ↗</a></> : ""}.</li>
                <li>Dépose ton image de fond dans <a href={`https://drive.google.com/drive/folders/${st.cut.background_folder}`} target="_blank" rel="noreferrer">📥 Dépose ton fond ici ↗</a>, ou colle son lien :</li>
              </ol>
              {st.cut.background_frame && <img className="frame-img" alt="image de ta vidéo" src={`https://drive.google.com/thumbnail?id=${st.cut.background_frame}&sz=w800`} />}
              <input className="input" placeholder="…ou le lien Drive de ton image de fond (optionnel)" value={bgNow} onChange={(e) => setBgNow(e.target.value)} />
              <label className="toggle" style={{ borderTop: 0 }}><input type="checkbox" checked={bgHasMe} onChange={(e) => setBgHasMe(e.target.checked)} /> Je suis dans cette image (je serai effacé)</label>
            </div>
          )}
          {st.cut?.decisions && <div className="links"><a href={`https://drive.google.com/file/d/${st.cut.decisions}/view`} target="_blank" rel="noreferrer">Prises retenues par Claude ↗</a></div>}
          <button className="btn wide" disabled={busy} onClick={() => act({ action: "continue", background_image: bgNow, background_has_me: bgHasMe }, "C'est parti : GPU Kaggle")}>Continuer</button>
          {msg && <div className="msg">{msg}</div>}
        </div>
      )}

      {st.post?.compare && (
        <div className="links" style={{ marginTop: 14 }}>
          <a href={`https://drive.google.com/file/d/${st.post.compare}/view`} target="_blank" rel="noreferrer">Avant / après du fond</a>
        </div>
      )}

      {st.storyboard?.png && (
        <div className="section">
          <h3>Storyboard</h3>
          <img className="sb-img" alt="storyboard" src={`https://drive.google.com/thumbnail?id=${st.storyboard.png}&sz=w2400`} />
          <div className="links">
            <a href={`https://drive.google.com/file/d/${st.storyboard.png}/view`} target="_blank" rel="noreferrer">Ouvrir en grand</a>
            {st.storyboard.folder_id && <a href={`https://drive.google.com/drive/folders/${st.storyboard.folder_id}`} target="_blank" rel="noreferrer">Dossier Drive</a>}
          </div>
          {md && <div className="md" style={{ marginTop: 12 }}>{md}</div>}
          {reviewing && (
            <div style={{ marginTop: 14 }}>
              <label className="label">Tes modifications (vide = j'accepte tel quel)</label>
              <textarea className="input" rows={5} value={notes} onChange={(e) => setNotes(e.target.value)}
                placeholder="ex. la caption à 0:12 c'est « Stack Overflow », enlève la carte à 0:40, plus de punch au début…" />
              <div className="row" style={{ marginTop: 10 }}>
                <button className="btn" disabled={busy} onClick={() => act({ action: "review", notes }, notes.trim() ? "Accepté : Claude applique tes notes dans le montage final" : "Accepté : le montage final démarre")}>
                  {notes.trim() ? "Accepter + mes notes → montage final" : "Accepter → montage final"}
                </button>
                <button className="btn ghost" disabled={busy || !notes.trim()} onClick={() => act({ action: "revise", notes }, "Envoyé : Claude applique tes notes et refait le storyboard")}>Envoyer mes modifications → nouveau storyboard</button>
              </div>
              <div className="m" style={{ marginTop: 6 }}>Accepter : tes notes vont directement dans la vidéo finale (musique et sons compris). Envoyer mes modifications : Claude refait un storyboard que tu valides à nouveau.</div>
            </div>
          )}
          {msg && <div className="msg">{msg}</div>}
        </div>
      )}

      {st.final?.video && (
        <div className="section">
          <h3>Vidéo finale</h3>
          <iframe className={`player ${st.prep?.orientation === "vertical" ? "v" : ""}`} src={`https://drive.google.com/file/d/${st.final.preview || st.final.video}/preview`} allow="autoplay" />
          <div className="links">
            <a href={`https://drive.google.com/uc?export=download&id=${st.final.video}`} target="_blank" rel="noreferrer">Télécharger (1080p)</a>
            <a href={`https://drive.google.com/file/d/${st.final.video}/view`} target="_blank" rel="noreferrer">Ouvrir dans Drive</a>
            {st.final.folder_id && <a href={`https://drive.google.com/drive/folders/${st.final.folder_id}`} target="_blank" rel="noreferrer">Dossier (SRT, rapport)</a>}
          </div>
          {stage === "done" && st.state === "done" && (
            <div style={{ marginTop: 14 }}>
              <label className="label">Modifier cette vidéo (Claude repart de la version finale)</label>
              <textarea className="input" rows={5} value={notes} onChange={(e) => setNotes(e.target.value)}
                placeholder="ex. beaucoup plus d'animations, plus créatives ; la caption à 0:12… ; musique plus énergique…" />
              <div className="row" style={{ marginTop: 10 }}>
                <button className="btn" disabled={busy || !notes.trim()} onClick={() => act({ action: "review", notes }, "Envoyé : Claude refait la vidéo finale avec tes notes")}>Refaire la vidéo finale avec mes notes</button>
                <button className="btn ghost" disabled={busy || !notes.trim()} onClick={() => act({ action: "revise", notes }, "Envoyé : Claude applique tes notes et refait un storyboard")}>Voir un storyboard d&apos;abord</button>
              </div>
            </div>
          )}
        </div>
      )}

      <div className="section danger">
        <button className="btn ghost" disabled={busy || running}
          title={running ? "Impossible pendant qu'une machine travaille dessus" : ""}
          onClick={async () => {
            if (!confirm(`Supprimer le projet « ${st.slug} » ? Son dossier Drive va dans la corbeille (récupérable 30 jours).`)) return;
            await act({ action: "delete" }, "Supprimé");
            location.reload();
          }}>Supprimer ce projet</button>
        {running && <span className="hint">Pendant qu'une machine travaille, attends la fin ou une erreur.</span>}
      </div>
    </div>
  );
}
