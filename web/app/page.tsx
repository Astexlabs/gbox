import "@fontsource/sarina";
import Image from "next/image";
import DotGrid from "./DotGrid";
import logo from "./gbox-logo.png";
import Heatwave from "./Heatwave";

function SectionGrid() {
  return (
    <div className="section-grid" aria-hidden="true">
      <DotGrid
        baseColor="#3a3446"
        activeColor="#ffffff"
        shape="circle"
        dotSize={5}
        gap={12}
        proximity={140}
        strength={0.55}
        bounce={0.4}
        tension={0.4}
        returnDuration={1.4}
        shockRadius={520}
        shockStrength={5}
        swell={0.15}
        stretch={0.2}
        glow={0.1}
        fade={1}
        intro={true}
      />
    </div>
  );
}

export default function Page() {
  return (
    <>
      <main className="page">
        <section className="hero">
          <div className="hero-intro">
            <Heatwave
              className="hero-heatwave"
              aria-hidden="true"
              colors={["#293b7d", "#536dbc", "#7771ee", "#a3b5ef", "#d2a4df"]}
              source="bottom"
              speed={0.6}
              grain={0.1}
              opacity={0.8}
              dpr={undefined}
            />
            <a className="app-icon" href="/" aria-label="gbox home">
              <Image src={logo} alt="" sizes="64px" priority />
            </a>
            <h1>
              <span
                className="brand-text"
                style={{ color: "#fff", fontSize: "2.3rem" }}
              >
                Meet gbox.
              </span>
              <br />
              <span>
                Ephemeral GPUs
                <br />
                over SSH and Rex.
              </span>
            </h1>
            <div className="actions">
              <a className="button primary" href="#download">
                <span aria-hidden="true">↓</span> Quick start
              </a>
              <a className="button secondary" href="#commands">
                Commands
              </a>
            </div>
            <ul
              className="platforms"
              aria-label="Supported platforms and tools"
            >
              Uses your Colab & Kaggle GPUs
            </ul>
          </div>
          <div
            className="hero-desktop"
            aria-label="Example gbox terminal session"
          >
            <div className="terminal">
              <div className="terminal-bar">
                <div className="traffic">
                  <i />
                  <i />
                  <i />
                </div>
                <span className="terminal-session">▣ &nbsp; workspace</span>
                <span className="terminal-tab">
                  <Image className="tab-icon" src={logo} alt="" sizes="20px" />{" "}
                  &nbsp; gbox <span className="dim">~</span>
                </span>
                <span className="terminal-controls" aria-hidden="true">
                  ◎ &nbsp; ⌘ &nbsp; +
                </span>
              </div>
              <div className="terminal-body">
                <div className="terminal-main">
                  <p>
                    <span className="terminal-user">you</span>@localhost{" "}
                    <span className="terminal-prompt">~ ❯</span> gbox{" "}
                    <span className="cyan">up kaggle --gpu T4</span>
                  </p>
                  <p className="cyan">⠋ Starting Kaggle box...</p>
                  <p className="cyan"> Waiting for the runtime to be ready</p>
                </div>
                <div className="terminal-side">
                  <p>
                    <span className="terminal-user">you</span>@localhost{" "}
                    <span className="terminal-prompt">~ ❯</span> gbox{" "}
                    <span className="cyan">up colab --gpu T4</span>
                  </p>
                  <p className="cyan">Creating Colab session...</p>
                  <p className="cyan">Testing native Colab SSH...</p>
                  <p>
                    <span className="terminal-user">you</span>@localhost{" "}
                    <span className="terminal-prompt">~ ❯</span>{" "}
                    <span className="cursor"> </span>
                  </p>
                </div>
              </div>
            </div>
          </div>
        </section>

        <section className="section">
          <SectionGrid />
          <h2>One CLI for short-lived GPU boxes and repeatable connects.</h2>
          <p>
            Boot a Colab or Kaggle accelerator, then ssh or rex into the same
            name until you tear it down. State lives locally, secrets stay
            permissioned, and teardown cleans up.
          </p>
        </section>

        <section className="section" id="transports">
          <h2>Make any remote GPU feel like localhost.</h2>
          <p>
            Boxes run where accelerators are cheapest. gbox brings them into one
            local workflow with a transport per provider and automatic
            fallbacks.
          </p>
          <div className="grid2">
            <div className="card">
              <h3>Transport per provider</h3>
              <p>
                Colab uses native proxy mode. Kaggle uses a zero-secret
                cloudflared tunnel. Add a Tailscale auth key and both get a
                tailnet path with SSH fallback.
              </p>
            </div>
            <div className="card">
              <h3>Local state that cleans up</h3>
              <p>
                Box records, SSH blocks, known hosts, and Rex hosts update on up
                and are removed on stop. No orphaned entries.
              </p>
            </div>
          </div>
        </section>

        <section className="section" id="workflow">
          <SectionGrid />
          <h2>Built to be driven by agents and scripts</h2>
          <p>
            gbox gives your agents and scripts a simple way to start a GPU box,
            check its status, connect over SSH, and clean up when they&apos;re
            done.
          </p>
          <pre className="workflow-code" id="commands">
            <code>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> doctor
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> up colab{" "}
                <span className="code-option">--gpu</span> T4
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> ls{" "}
                <span className="code-option">--check</span>
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> ssh my-box{" "}
                <span className="code-option">--</span> nvidia-smi
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> stop my-box
              </span>
            </code>
          </pre>
        </section>

        <section className="section">
          <h2>Made for every box you spin up.</h2>
          <p>
            One naming scheme across providers, DNS-safe and valid for SSH, Rex,
            and Tailscale hostnames.
          </p>
          <ul className="feature-grid">
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <rect x="4" y="6" width="24" height="20" rx="3" />
                <path d="m9 13 4 3-4 3m7 1h7" />
              </svg>
              <strong>Native SSH</strong>Standard ssh config blocks per box.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <rect x="4" y="5" width="24" height="9" rx="2" />
                <rect x="4" y="18" width="24" height="9" rx="2" />
                <path d="M9 9.5h.1M9 22.5h.1M14 9.5h9M14 22.5h9" />
              </svg>
              <strong>Rex first</strong>
              <code>rex -S</code> endpoints registered on boot.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <circle cx="16" cy="16" r="11" />
                <path d="M5 16h5l3-5 4 10 3-5h7" />
              </svg>
              <strong>Reachability</strong>
              Live checks before you connect.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <path d="M16 3 26 7v8c0 6-4 10-10 13C10 25 6 21 6 15V7z" />
                <rect x="12" y="14" width="8" height="7" rx="1" />
                <path d="M14 14v-2a2 2 0 0 1 4 0v2" />
              </svg>
              <strong>Secret hygiene</strong>
              Tailscale keys stay out of logs and disk perms stay tight.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <rect x="8" y="8" width="16" height="16" rx="2" />
                <rect x="12" y="12" width="8" height="8" rx="1" />
                <path d="M12 4v4m4-4v4m4-4v4m-8 16v4m4-4v4m4-4v4M4 12h4m-4 4h4m-4 4h4m16-8h4m-4 4h4m-4 4h4" />
              </svg>
              <strong>GPU choice</strong>T4, P100, and TPU shapes per provider.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <circle cx="16" cy="17" r="10" />
                <path d="M16 11v6l4 2M13 3h6m-3 0v4" />
              </svg>
              <strong>Idle control</strong>Kaggle idle minutes and max hours.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <path d="M5 9h22M5 16h22M5 23h22" />
                <circle cx="11" cy="9" r="2" fill="#151713" />
                <circle cx="21" cy="16" r="2" fill="#151713" />
                <circle cx="13" cy="23" r="2" fill="#151713" />
              </svg>
              <strong>Make it yours</strong>
              Defaults via gbox config show, set, and unset.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <path d="m11 9-7 7 7 7m10-14 7 7-7 7M18 6l-4 20" />
              </svg>
              <strong>Scriptable</strong>Stable names and exit codes for agents.
            </li>
          </ul>
        </section>

        <section className="section cta" id="download">
          <SectionGrid />
          <h2>Get an ephemeral GPU in minutes</h2>
          <p>Check prerequisites, boot one box, stop it when done.</p>
          <pre className="workflow-code">
            <code>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> doctor
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> up kaggle{" "}
                <span className="code-option">--gpu</span> T4
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> stop kaggle-t4-abc123
              </span>
            </code>
          </pre>
        </section>

        <footer className="footer">
          <div className="footer-cta">
            <div className="footer-title">
              <span className="app-icon" aria-hidden="true">
                <Image src={logo} alt="" sizes="64px" />
              </span>
              <span>Get started with gbox</span>
            </div>
            <div className="footer-actions">
              <a className="button secondary" href="#commands">
                Commands
              </a>
              <a className="button primary" href="#download">
                <span aria-hidden="true">↓</span> Quick start
              </a>
            </div>
          </div>
          <div className="footer-bottom">
            <a
              href="/"
              className="brand-text"
              style={{ color: "#fff", fontSize: "2.3rem" }}
            >
              gbox
            </a>
            <span className="footer-rule flex-1" />
            <a href="#transports">Transports</a>
            <a href="#workflow">Workflow</a>
            <span>Colab and Kaggle GPUs over SSH and Rex</span>
          </div>
        </footer>
      </main>
    </>
  );
}
