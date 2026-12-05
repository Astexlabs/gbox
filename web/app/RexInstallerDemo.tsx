"use client";

import { useEffect, useState } from "react";

type NodeState = "missing" | "warn" | "spinning" | "ok";

type StepPhase =
  | "idle"
  | "uv"
  | "ssh"
  | "cf"
  | "gbox"
  | "colab"
  | "kaggle_install"
  | "kaggle_auth"
  | "rex"
  | "ts_open"
  | "ts_type"
  | "ts_saved"
  | "done";

const BRAILLE = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

const TIMELINE: Array<{ phase: StepPhase; ms: number }> = [
  { phase: "idle", ms: 900 },
  { phase: "uv", ms: 950 },
  { phase: "ssh", ms: 850 },
  { phase: "cf", ms: 950 },
  { phase: "gbox", ms: 1000 },
  { phase: "colab", ms: 950 },
  { phase: "kaggle_install", ms: 950 },
  { phase: "kaggle_auth", ms: 1050 },
  { phase: "rex", ms: 800 },
  { phase: "ts_open", ms: 650 },
  { phase: "ts_type", ms: 1600 },
  { phase: "ts_saved", ms: 850 },
  { phase: "done", ms: 2600 },
];

const PHASE_ORDER: Record<StepPhase, number> = {
  idle: 0,
  uv: 1,
  ssh: 2,
  cf: 3,
  gbox: 4,
  colab: 5,
  kaggle_install: 6,
  kaggle_auth: 7,
  rex: 8,
  ts_open: 9,
  ts_type: 10,
  ts_saved: 11,
  done: 12,
};

export default function RexInstallerDemo() {
  const [phaseIdx, setPhaseIdx] = useState(0);
  const [frame, setFrame] = useState(0);
  const [tsDots, setTsDots] = useState(0);

  const phase = TIMELINE[phaseIdx].phase;
  const order = PHASE_ORDER[phase];

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setPhaseIdx((prev) => (prev + 1) % TIMELINE.length);
    }, TIMELINE[phaseIdx].ms);
    return () => window.clearTimeout(timer);
  }, [phaseIdx]);

  useEffect(() => {
    const spin = window.setInterval(() => {
      setFrame((f) => (f + 1) % BRAILLE.length);
    }, 85);
    return () => window.clearInterval(spin);
  }, []);

  useEffect(() => {
    if (phase !== "ts_type") {
      setTsDots(phase === "ts_saved" || phase === "done" ? 16 : 0);
      return;
    }
    setTsDots(0);
    const typer = window.setInterval(() => {
      setTsDots((n) => (n < 16 ? n + 1 : 16));
    }, 80);
    return () => window.clearInterval(typer);
  }, [phase]);

  const spinner = BRAILLE[frame];

  const uvState: NodeState =
    phase === "uv" ? "spinning" : order > 1 ? "ok" : "missing";
  const sshState: NodeState =
    phase === "ssh" ? "spinning" : order > 2 ? "ok" : "missing";
  const cfState: NodeState =
    phase === "cf" ? "spinning" : order > 3 ? "ok" : "missing";
  const gboxState: NodeState =
    phase === "gbox" ? "spinning" : order > 4 ? "ok" : "missing";
  const colabState: NodeState =
    phase === "colab" ? "spinning" : order > 5 ? "ok" : "warn";
  const kaggleState: NodeState =
    phase === "kaggle_install" || phase === "kaggle_auth"
      ? "spinning"
      : order > 7
        ? "ok"
        : "missing";
  const rexState: NodeState =
    phase === "rex" ? "spinning" : order > 8 ? "ok" : "warn";
  const tsState: NodeState = order >= 11 ? "ok" : "missing";

  const kaggleExpanded =
    phase === "kaggle_install" ||
    phase === "kaggle_auth" ||
    phase === "rex" ||
    phase === "ts_open" ||
    phase === "ts_type";
  const tsExpanded = phase === "ts_open" || phase === "ts_type";

  const activeRow =
    phase === "idle" || phase === "uv"
      ? "uv"
      : phase === "ssh"
        ? "ssh"
        : phase === "cf"
          ? "cf"
          : phase === "gbox"
            ? "gbox"
            : phase === "colab"
              ? "colab"
              : phase === "kaggle_install" || phase === "kaggle_auth"
                ? "kaggle"
                : phase === "rex"
                  ? "rex"
                  : phase === "ts_open" ||
                      phase === "ts_type" ||
                      phase === "ts_saved"
                    ? "ts"
                    : "finish";

  const nextLabel =
    uvState !== "ok"
      ? "Next: Install uv"
      : sshState !== "ok"
        ? "Next: Generate SSH key"
        : cfState !== "ok"
          ? "Next: Install cloudflared"
          : gboxState !== "ok"
            ? "Next: Install gbox"
            : null;

  const statusText = (() => {
    switch (phase) {
      case "idle":
        return {
          icon: "·",
          tone: "muted",
          text: "Press enter on any item to run it, → for options, or a to install all.",
        };
      case "uv":
        return {
          icon: spinner,
          tone: "violet",
          text: "Installing uv & updating ~/.config/fish/config.fish...",
        };
      case "ssh":
        return {
          icon: spinner,
          tone: "violet",
          text: "Generating ~/.ssh/id_ed25519...",
        };
      case "cf":
        return {
          icon: spinner,
          tone: "violet",
          text: "Installing cloudflared via Homebrew...",
        };
      case "gbox":
        return {
          icon: spinner,
          tone: "violet",
          text: "Installing latest gbox...",
        };
      case "colab":
        return {
          icon: spinner,
          tone: "violet",
          text: "Updating google-colab-cli & verifying OAuth...",
        };
      case "kaggle_install":
        return {
          icon: spinner,
          tone: "violet",
          text: "Installing kaggle CLI...",
        };
      case "kaggle_auth":
        return {
          icon: spinner,
          tone: "violet",
          text: "Completing Kaggle authentication...",
        };
      case "rex":
        return {
          icon: spinner,
          tone: "violet",
          text: "Symlinking Rex.app CLI → ~/.local/bin/rex...",
        };
      case "ts_open":
      case "ts_type":
        return {
          icon: "·",
          tone: "sky",
          text: "Paste Tailscale auth key (tskey-...) — enter to save, esc to cancel",
        };
      case "ts_saved":
        return { icon: "✓", tone: "green", text: "Saved Tailscale auth key" };
      case "done":
        return {
          icon: "✓",
          tone: "green",
          text: "gbox is ready · run `gbox up colab --gpu T4 --open`",
        };
    }
  })();

  const renderIcon = (st: NodeState) => {
    if (st === "spinning")
      return <span className="rex-ic violet">{spinner}</span>;
    if (st === "ok") return <span className="rex-ic green">●</span>;
    if (st === "warn") return <span className="rex-ic yellow">◐</span>;
    return <span className="rex-ic muted">○</span>;
  };

  return (
    <div
      className="rex-window"
      aria-label="Interactive gbox installer running inside Rex"
    >
      <div className="rex-titlebar">
        <div className="traffic" aria-hidden="true">
          <i />
          <i />
          <i />
        </div>

        <div className="rex-host-group" aria-hidden="true">
          <svg className="rex-sidebar-icon" viewBox="0 0 16 14" fill="none">
            <rect
              x="1"
              y="1"
              width="14"
              height="12"
              rx="2.5"
              stroke="currentColor"
              strokeWidth="1.2"
            />
            <line
              x1="5.2"
              y1="1.5"
              x2="5.2"
              y2="12.5"
              stroke="currentColor"
              strokeWidth="1.2"
            />
          </svg>
          <div className="rex-host-meta">
            <span className="rex-host-name">colab-g4-rex</span>
            <span className="rex-host-sub">This Mac</span>
          </div>
        </div>

        <div className="rex-tab" aria-hidden="true">
          <span className="rex-tab-badge">&gt;_</span>
          <span className="rex-tab-title">bash ~</span>
        </div>

        <div className="rex-toolbar-right" aria-hidden="true">
          <svg viewBox="0 0 18 14" fill="none" className="rex-eye-icon">
            <path
              d="M1.5 7C3.4 3.6 6 2 9 2s5.6 1.6 7.5 5c-1.9 3.4-4.5 5-7.5 5S3.4 10.4 1.5 7Z"
              stroke="currentColor"
              strokeWidth="1.2"
            />
            <circle
              cx="9"
              cy="7"
              r="2"
              stroke="currentColor"
              strokeWidth="1.2"
            />
          </svg>
          <span className="rex-cmd-icon">⌘</span>
          <span className="rex-plus-icon">+</span>
        </div>
      </div>

      <div className="rex-pane">
        <div className="rex-prompt-line">
          <span className="rex-user">user@macbook</span>{" "}
          <span className="rex-arrow">~&gt;</span>{" "}
          <span className="rex-cmd">curl -fsSL</span>{" "}
          <span className="rex-url">
            https://gbox-seven.vercel.app/install.sh
          </span>{" "}
          <span className="rex-cmd">| sh</span>
        </div>

        <div className="rex-dots" aria-hidden="true">
          - - - - - - - - - - - - - - - - - - - - - - -
        </div>

        <div className="rex-wordmark-wrap" aria-hidden="true">
          <span className="rex-wordmark p-1" style={{padding: "10px"}}>gbox</span>
        </div>

        <div className="rex-intro-copy">
          <div>
            <strong className="rex-ink">Meet gbox.</strong>{" "}
            <span className="rex-muted">Ephemeral GPUs over SSH and Rex.</span>
          </div>
          <div>
            <span className="rex-sky">macOS · arm64</span>
            <span className="rex-line-dot"> · </span>
            <span className="rex-muted">Uses your Colab &amp; Kaggle GPUs</span>
          </div>
        </div>

        <div className="rex-dots" aria-hidden="true">
          - - - - - - - - - - - - - - - - - - - - - - -
        </div>

        <div className="rex-setup-head">
          <span className="rex-ic violet">◆</span>{" "}
          <strong className="rex-ink">Setup</strong>
          <span className="rex-hints">
            ↑/↓ move · enter run · → options · a all · q done
          </span>
        </div>
        <div className="rex-rule" />

        <div className="rex-tree">
          <div className={`rex-row ${activeRow === "uv" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "uv" ? "❯" : " "}</span>
            <span className="rex-chev">{activeRow === "uv" ? "▸" : " "}</span>
            {renderIcon(uvState)}
            <span className="rex-name">uv</span>
            <span className="rex-detail">
              {uvState === "ok" ? "uv 0.11.23" : "not installed (required)"}
            </span>
          </div>

          <div className={`rex-row ${activeRow === "ssh" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "ssh" ? "❯" : " "}</span>
            <span className="rex-chev">{activeRow === "ssh" ? "▸" : " "}</span>
            {renderIcon(sshState)}
            <span className="rex-name">SSH key</span>
            <span className="rex-detail">
              {sshState === "ok"
                ? "/Users/ableez/.ssh/id_ed25519"
                : "no key in ~/.ssh"}
            </span>
          </div>

          <div className={`rex-row ${activeRow === "cf" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "cf" ? "❯" : " "}</span>
            <span className="rex-chev">{activeRow === "cf" ? "▸" : " "}</span>
            {renderIcon(cfState)}
            <span className="rex-name">cloudflared</span>
            <span className="rex-detail">
              {cfState === "ok"
                ? "v2026.8.1 · zero-secret tunnels"
                : "not installed (recommended)"}
            </span>
          </div>

          <div className={`rex-row ${activeRow === "gbox" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "gbox" ? "❯" : " "}</span>
            <span className="rex-chev">{activeRow === "gbox" ? "▸" : " "}</span>
            {renderIcon(gboxState)}
            <span className="rex-name">gbox</span>
            <span className="rex-detail">
              {gboxState === "ok" ? "gbox 0.1.0" : "not installed"}
            </span>
          </div>

          <div
            className={`rex-row ${activeRow === "colab" ? "is-active" : ""}`}
          >
            <span className="rex-ptr">{activeRow === "colab" ? "❯" : " "}</span>
            <span className="rex-chev">
              {activeRow === "colab" ? "▸" : " "}
            </span>
            {renderIcon(colabState)}
            <span className="rex-name">Colab CLI</span>
            <span className="rex-detail">
              {colabState === "ok"
                ? "v0.8.0 · authenticated"
                : "v0.7.5 · not signed in"}
            </span>
          </div>

          <div
            className={`rex-row ${activeRow === "kaggle" ? "is-active" : ""}`}
          >
            <span className="rex-ptr">
              {activeRow === "kaggle" ? "❯" : " "}
            </span>
            <span className="rex-chev">
              {kaggleExpanded ? "▾" : activeRow === "kaggle" ? "▸" : " "}
            </span>
            {renderIcon(kaggleState)}
            <span className="rex-name">Kaggle CLI</span>
            <span className="rex-detail">
              {order > 7
                ? "Kaggle CLI 2.2.5 · authenticated"
                : order === 7
                  ? "Kaggle CLI 2.2.5 · not signed in"
                  : "not installed (optional)"}
            </span>
          </div>

          {kaggleExpanded && (
            <div className="rex-children">
              <div className="rex-child">
                <span className="rex-branch">├─</span>
                <span className={`rex-ic ${order > 6 ? "green" : "violet"}`}>
                  {phase === "kaggle_install" ? spinner : "✓"}
                </span>
                <span className={order > 6 ? "rex-muted" : "rex-ink"}>
                  Update kaggle CLI to latest
                </span>
              </div>
              <div className="rex-child">
                <span className="rex-branch">└─</span>
                <span
                  className={`rex-ic ${order > 7 ? "green" : phase === "kaggle_auth" ? "violet" : "muted"}`}
                >
                  {phase === "kaggle_auth" ? spinner : order > 7 ? "✓" : "○"}
                </span>
                <span
                  className={phase === "kaggle_auth" ? "rex-ink" : "rex-muted"}
                >
                  Re-authenticate Kaggle
                </span>
              </div>
            </div>
          )}

          <div className={`rex-row ${activeRow === "rex" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "rex" ? "❯" : " "}</span>
            <span className="rex-chev">{activeRow === "rex" ? "▸" : " "}</span>
            {renderIcon(rexState)}
            <span className="rex-name">Rex CLI</span>
            <span className="rex-detail">
              {rexState === "ok"
                ? "rex 1.0.1-preview.1"
                : "Rex.app found (not symlinked)"}
            </span>
          </div>

          <div className={`rex-row ${activeRow === "ts" ? "is-active" : ""}`}>
            <span className="rex-ptr">{activeRow === "ts" ? "❯" : " "}</span>
            <span className="rex-chev">
              {tsExpanded ? "▾" : activeRow === "ts" ? "▸" : " "}
            </span>
            {renderIcon(tsState)}
            <span className="rex-name">Tailscale</span>
            <span className="rex-detail">
              {tsState === "ok"
                ? "auth key configured"
                : "optional (cloudflared works without it)"}
            </span>
          </div>

          {tsExpanded && (
            <div className="rex-ts-input-row">
              <span className="rex-branch">└─</span>
              <span className="rex-ts-box">
                {tsDots === 0 ? (
                  <>
                    <span className="rex-caret">▎</span>
                    <span className="rex-muted">tskey-auth-...</span>
                  </>
                ) : (
                  <>
                    <span className="rex-ink">{"•".repeat(tsDots)}</span>
                    <span className="rex-caret">▎</span>
                  </>
                )}
              </span>
              <span className="rex-muted">enter save · esc cancel</span>
            </div>
          )}
        </div>

        <div className="rex-cta-row">
          {nextLabel ? (
            <span className="rex-cta-next">[ {nextLabel} ]</span>
          ) : activeRow === "finish" ? (
            <>
              <span className="rex-ptr">❯</span>
              <span className="rex-cta-pill">Finish &amp; Continue</span>
              <span className="rex-muted">or press q</span>
            </>
          ) : (
            <span className="rex-cta-next">[ Finish &amp; Continue ]</span>
          )}
        </div>

        <div className="rex-status-line">
          <span className={`rex-ic ${statusText.tone}`}>{statusText.icon}</span>{" "}
          <span
            className={statusText.tone === "muted" ? "rex-muted" : "rex-ink"}
          >
            {statusText.text}
          </span>
        </div>
      </div>
    </div>
  );
}
