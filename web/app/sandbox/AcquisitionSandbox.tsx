"use client";

import { useEffect, useRef, useState } from "react";

type LineKind = "cmd" | "header" | "step" | "detail" | "done" | "fail" | "error" | "muted";
type ScenarioId = "kaggle-ok" | "kaggle-timeout" | "colab-ok";

type MockLine = { text: string; kind: LineKind; wait: number };

const SCENARIOS: Record<ScenarioId, { label: string; command: string; lines: MockLine[] }> = {
  "kaggle-ok": {
    label: "Kaggle · queued then ready",
    command: "gbox up kaggle vpskg",
    lines: [
      { text: "gbox up kaggle vpskg", kind: "cmd", wait: 0 },
      { text: "Spawning kaggle box 'vpskg'...", kind: "header", wait: 500 },
      { text: "├─ [+0s] Kaggle GPU quota: 30.00h remaining (refreshes 2026-12-12T00:00:00+00:00)", kind: "step", wait: 600 },
      { text: "├─ [+0s] Pushing private Kaggle kernel 'astexlabs/gbox-vpskg' (T4, cloudflared)...", kind: "step", wait: 700 },
      { text: "├─ [+8s] Waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to boot and open tunnel...", kind: "step", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 16s/5m)', kind: "detail", wait: 900 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 48s/5m)', kind: "detail", wait: 900 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 1m20s/5m)', kind: "detail", wait: 900 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.RUNNING" (waited 1m36s/5m)', kind: "detail", wait: 900 },
      { text: "├─ [+1m40s] Configuring ~/.ssh/config host 'vpskg'...", kind: "step", wait: 600 },
      { text: "├─ [+1m41s] Verifying SSH connectivity to 'vpskg'...", kind: "step", wait: 700 },
      { text: "├─ [+1m52s] Registering 'vpskg' in Rex hosts...", kind: "step", wait: 600 },
      { text: "└─ [+1m52s] Done in 1m 52s", kind: "done", wait: 500 },
      { text: "Box ready: vpskg (kaggle · T4 · cloudflared)", kind: "muted", wait: 400 },
      { text: "SSH: ssh vpskg · teardown: gbox stop vpskg", kind: "muted", wait: 300 },
    ],
  },
  "kaggle-timeout": {
    label: "Kaggle · timeout failure",
    command: "gbox up kaggle vpskg",
    lines: [
      { text: "gbox up kaggle vpskg", kind: "cmd", wait: 0 },
      { text: "Spawning kaggle box 'vpskg'...", kind: "header", wait: 500 },
      { text: "├─ [+0s] Kaggle GPU quota: 30.00h remaining (refreshes 2026-12-12T00:00:00+00:00)", kind: "step", wait: 600 },
      { text: "├─ [+0s] Pushing private Kaggle kernel 'astexlabs/gbox-vpskg' (T4, cloudflared)...", kind: "step", wait: 700 },
      { text: "├─ [+8s] Waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to boot and open tunnel...", kind: "step", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 16s/5m)', kind: "detail", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 48s/5m)', kind: "detail", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 1m20s/5m)', kind: "detail", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 2m24s/5m)', kind: "detail", wait: 800 },
      { text: '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 4m32s/5m)', kind: "detail", wait: 800 },
      { text: "├─ [+5m00s] Rolling back Kaggle kernel 'astexlabs/gbox-vpskg' after failure...", kind: "step", wait: 700 },
      { text: "└─ [+5m00s] Failed after 5m 00s", kind: "fail", wait: 500 },
      { text: "Error: Timed out after 300s waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to become ready.", kind: "error", wait: 600 },
      { text: 'Last Kaggle status: astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED"', kind: "error", wait: 250 },
      { text: "Likely cause: the kernel stayed queued — Kaggle GPU capacity or weekly quota is the usual bottleneck (see `gbox usage kaggle` for remaining hours)", kind: "error", wait: 250 },
      { text: "Try: retry with `gbox up kaggle vpskg`, raise --timeout, or switch GPU (`gbox gpus kaggle`, e.g. `--gpu T4X2`)", kind: "error", wait: 250 },
      { text: "The kernel was rolled back (delete attempted) after this failure, so `kaggle kernels status astexlabs/gbox-vpskg` will not find it.", kind: "error", wait: 250 },
      { text: "--- Logs (tail) --- (no logs captured)", kind: "muted", wait: 400 },
    ],
  },
  "colab-ok": {
    label: "Colab · fallback to tunnel",
    command: "gbox up colab demo1 --gpu T4",
    lines: [
      { text: "gbox up colab demo1 --gpu T4", kind: "cmd", wait: 0 },
      { text: "Spawning colab box 'demo1'...", kind: "header", wait: 500 },
      { text: "├─ [+0s] Creating Colab session 'demo1' (T4)...", kind: "step", wait: 800 },
      { text: "├─ [+18s] Testing native Colab SSH on 'demo1'...", kind: "step", wait: 700 },
      { text: "├─ [+19s] Native Colab SSH unavailable (falling back to sshd + cloudflared)...", kind: "step", wait: 700 },
      { text: "├─ [+20s] Bootstrapping 'demo1' (cloudflared + Rex)...", kind: "step", wait: 900 },
      { text: "├─ [+44s] Waiting for DNS propagation of 'orange-lion-1234.trycloudflare.com'...", kind: "step", wait: 700 },
      { text: "├─ [+48s] Verifying SSH tunnel to 'demo1'...", kind: "step", wait: 700 },
      { text: "├─ [+58s] Registering 'demo1' in Rex hosts...", kind: "step", wait: 600 },
      { text: "└─ [+58s] Done in 58s", kind: "done", wait: 500 },
      { text: "Box ready: demo1 (colab · T4 · cloudflared)", kind: "muted", wait: 400 },
      { text: "SSH: ssh demo1 · teardown: gbox stop demo1", kind: "muted", wait: 300 },
    ],
  },
};

const SCENARIO_IDS = Object.keys(SCENARIOS) as ScenarioId[];

export default function AcquisitionSandbox() {
  const [scenarioId, setScenarioId] = useState<ScenarioId>("kaggle-ok");
  const [shown, setShown] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [fast, setFast] = useState(false);
  const paneRef = useRef<HTMLDivElement>(null);

  const scenario = SCENARIOS[scenarioId];
  const lines = scenario.lines;
  const finished = shown >= lines.length;

  useEffect(() => {
    setShown(0);
    setPlaying(true);
  }, [scenarioId]);

  useEffect(() => {
    if (!playing || finished) return;
    const timer = window.setTimeout(
      () => setShown((count) => count + 1),
      lines[shown].wait / (fast ? 2.5 : 1),
    );
    return () => window.clearTimeout(timer);
  }, [playing, finished, shown, lines, fast]);

  useEffect(() => {
    const pane = paneRef.current;
    if (pane) pane.scrollTop = pane.scrollHeight;
  }, [shown]);

  const replay = () => {
    setShown(0);
    setPlaying(true);
  };

  return (
    <div>
      <div className="sandbox-controls" role="group" aria-label="Sandbox controls">
        {SCENARIO_IDS.map((id) => (
          <button
            key={id}
            type="button"
            className="sandbox-btn"
            aria-pressed={id === scenarioId}
            onClick={() => setScenarioId(id)}
          >
            {SCENARIOS[id].label}
          </button>
        ))}
        <span className="sandbox-controls-spacer" />
        <button type="button" className="sandbox-btn" onClick={replay}>
          ↻ Replay
        </button>
        <button
          type="button"
          className="sandbox-btn"
          aria-pressed={playing}
          onClick={() => setPlaying((value) => !value)}
        >
          {playing ? "⏸ Pause" : "▶ Play"}
        </button>
        <button
          type="button"
          className="sandbox-btn"
          aria-pressed={fast}
          onClick={() => setFast((value) => !value)}
        >
          {fast ? "2.5× speed" : "1× speed"}
        </button>
      </div>

      <div className="rex-window sandbox-window" aria-label={`Mocked terminal: ${scenario.command}`}>
        <div className="rex-titlebar">
          <div className="traffic" aria-hidden="true">
            <i />
            <i />
            <i />
          </div>
          <div className="rex-tab" aria-hidden="true">
            <span className="rex-tab-badge">&gt;_</span>
            <span className="rex-tab-title">bash ~/sandbox — mocked</span>
          </div>
          <div className="rex-toolbar-right" aria-hidden="true">
            <span>mocked view · no box is spawned</span>
          </div>
        </div>

        <div className="rex-pane sandbox-pane" ref={paneRef}>
          <div className="rex-prompt-line">
            <span className="rex-user">user@macbook</span>{" "}
            <span className="rex-arrow">~&gt;</span>{" "}
            <span className="rex-cmd">{scenario.command}</span>
          </div>
          {lines.slice(0, shown).map((line, index) =>
            line.kind === "cmd" ? null : (
              <div key={index} className={`sandbox-line is-${line.kind}`}>
                {line.text}
              </div>
            ),
          )}
          {!finished && <div className="sandbox-caret" aria-hidden="true">▋</div>}
        </div>
      </div>
    </div>
  );
}
