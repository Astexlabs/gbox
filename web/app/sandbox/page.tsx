import type { Metadata } from "next";
import AcquisitionSandbox from "./AcquisitionSandbox";

export const metadata: Metadata = {
  title: "gbox sandbox — mocked box acquisition",
  description:
    "Play with mocked gbox up runs: the persistent step-tree log for Colab and Kaggle box acquisition, including failure reporting.",
};

export default function SandboxPage() {
  return (
    <main className="sandbox-page">
      <a className="sandbox-back" href="/">
        ← gbox
      </a>
      <h1>Acquisition sandbox</h1>
      <p className="sandbox-intro">
        Mocked <code>gbox up</code> runs — the persistent step-tree log that replaces the
        one-line spinner, plus the failure reporting for a Kaggle kernel that times out queued.
        Nothing here spawns a real box.
      </p>
      <AcquisitionSandbox />
      <p className="sandbox-note">
        Timestamps and the <code>(waited 16s/5m)</code> poll detail are scripted for playback.
        In a real terminal the same lines appear live as each step starts and stays on screen.
      </p>
    </main>
  );
}
