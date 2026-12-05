// Starts the GitHub Actions workflows (fine-grained token with "Actions: write" on the repo). Server-only.
export async function dispatch(workflow: string, inputs: Record<string, string>) {
  const repo = process.env.GITHUB_REPO || "anassajrx/video-editorV";
  const ref = process.env.GITHUB_REF || "main";
  const r = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${process.env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref, inputs }),
    cache: "no-store",
  });
  if (r.status !== 204) throw new Error(`GitHub dispatch ${workflow} failed (${r.status}): ${(await r.text()).slice(0, 300)}`);
}

// State of one workflow run (to detect a run that was cancelled / crashed before it could write status.json).
export async function runState(runId: string): Promise<{ status: string; conclusion: string | null; url: string } | null> {
  const repo = process.env.GITHUB_REPO || "anassajrx/video-editorV";
  const r = await fetch(`https://api.github.com/repos/${repo}/actions/runs/${runId}`, {
    headers: { Authorization: `Bearer ${process.env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json" },
    cache: "no-store",
  });
  if (!r.ok) return null;
  const j = await r.json();
  return { status: j.status, conclusion: j.conclusion, url: j.html_url };
}

// Newest runs of a workflow (when status.json has no run yet: was it even started?).
export async function latestRuns(workflow: string, n = 5) {
  const repo = process.env.GITHUB_REPO || "anassajrx/video-editorV";
  const r = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${workflow}/runs?per_page=${n}`, {
    headers: { Authorization: `Bearer ${process.env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json" },
    cache: "no-store",
  });
  if (!r.ok) return [];
  return ((await r.json()).workflow_runs || []) as { id: number; status: string; conclusion: string | null; created_at: string; html_url: string }[];
}
