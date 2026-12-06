// Fast, resumable render: the video is split into pieces rendered AT THE SAME TIME, one per CPU core (each piece
// with concurrency 1: measured 2.5x faster than one render using all cores, which waits on video decoding), the audio
// is rendered alongside, then everything is joined. Pieces already on disk are skipped: just run it again after a crash.
// Usage: node scripts/render-chunks.mjs <compositionId> <out.mp4> [chunkFrames=0 (auto: one piece per core)] [crf=18] [workers=cores]
// Prints "PROGRESS done/total frames (x%), N fps, ~M min left" every 2 s (the platform shows it on the website).
import { bundle } from "@remotion/bundler";
import { renderMedia, selectComposition } from "@remotion/renderer";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const [, , id, out, chunkArg = "0", crfArg = "18", workersArg] = process.argv;
const W = Math.max(1, parseInt(workersArg || String(os.availableParallelism?.() ?? os.cpus().length), 10));
const dir = path.join(path.dirname(out), `${id}-chunks`);
fs.mkdirSync(dir, { recursive: true });
const serveUrl = await bundle({ entryPoint: path.resolve("src/index.ts") });
const composition = await selectComposition({ serveUrl, id });
const total = composition.durationInFrames;
const N = parseInt(chunkArg, 10) > 0 ? parseInt(chunkArg, 10) : Math.ceil(total / W);
const chunks = [];
for (let a = 0; a < total; a += N) chunks.push([a, Math.min(total, a + N) - 1]);
const file = (i) => path.join(dir, `c${String(i).padStart(3, "0")}.mp4`);
const progress = new Array(chunks.length).fill(0);
chunks.forEach(([a, b], i) => { if (fs.existsSync(file(i))) progress[i] = b - a + 1; });
const startDone = progress.reduce((s, x) => s + x, 0);
const t0 = Date.now();
const report = () => {
  const done = progress.reduce((s, x) => s + x, 0);
  const fps = (done - startDone) / Math.max(0.001, (Date.now() - t0) / 1000);
  const sec = fps > 0 ? (total - done) / fps : -1;
  const left = sec < 0 ? "starting" : sec < 90 ? `~${Math.round(sec)} s left` : `~${(sec / 60).toFixed(1)} min left`;
  console.log(`PROGRESS ${done}/${total} frames (${Math.round((100 * done) / total)}%), ${fps.toFixed(1)} fps, ${left}`);
};
const timer = setInterval(report, 2000);
console.log(`render: ${chunks.length} piece(s) of <= ${N} frames, ${W} at the same time`);

const todo = chunks.map((c, i) => i).filter((i) => !fs.existsSync(file(i)));
const worker = async () => {
  while (todo.length) {
    const i = todo.shift();
    const [a, b] = chunks[i];
    const part = file(i).replace(/\.mp4$/, ".part.mp4");
    await renderMedia({ composition, serveUrl, codec: "h264", crf: parseInt(crfArg, 10), muted: true, frameRange: [a, b],
      outputLocation: part, concurrency: 1, onProgress: ({ renderedFrames }) => { progress[i] = renderedFrames; } });
    fs.renameSync(part, file(i));
    progress[i] = b - a + 1;
  }
};
const wav = path.join(dir, "audio.wav");
const audio = fs.existsSync(wav) ? Promise.resolve() : renderMedia({ composition, serveUrl, codec: "wav", outputLocation: wav + ".part.wav", concurrency: 1 })
  .then(() => { fs.renameSync(wav + ".part.wav", wav); console.log("PROGRESS audio done"); });
await Promise.all([...Array.from({ length: Math.min(W, todo.length) }, worker), audio]);
clearInterval(timer);
report();

const list = path.join(dir, "list.txt");
fs.writeFileSync(list, chunks.map((_, i) => `file 'c${String(i).padStart(3, "0")}.mp4'`).join("\n"));
const r = spawnSync("ffmpeg", ["-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", list, "-i", wav, "-map", "0:v", "-map", "1:a",
  "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", out], { encoding: "utf8" });
if (r.status !== 0) throw new Error(r.stderr);
console.log("DONE", out, `in ${((Date.now() - t0) / 60000).toFixed(1)} min`);
