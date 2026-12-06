// `semgen serve` through the Vite proxy: POST /v1/construct runs the same pipeline as the CLI.

async function call(path: string, init?: RequestInit): Promise<Response> {
  const r = await fetch(path, init);
  if (!r.ok && r.status !== 202) throw new Error(`HTTP ${r.status}: ${await r.text()}`);
  return r;
}

export interface Job {
  job_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  error: { type: string; message: string } | null;
}

export async function getReady(): Promise<{ status: string; error?: string | null }> {
  return (await fetch("/ready")).json();   // 503 while loading still carries a JSON body
}

export async function construct(patients: string[] | null, onStatus: (s: string) => void): Promise<any> {
  let job: Job = await (await call("/v1/construct?wait=30", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ patients }),
  })).json();
  while (job.status === "queued" || job.status === "running") {
    onStatus(job.status);
    await new Promise((res) => setTimeout(res, 1500));
    job = await (await call(`/v1/jobs/${job.job_id}`)).json();
  }
  if (job.status === "failed") throw new Error(`${job.error?.type}: ${job.error?.message}`);
  return (await call(`/v1/jobs/${job.job_id}/result`)).json();
}
