import "@fontsource/sarina";
import Image from "next/image";
import DotGrid from "./DotGrid";
import logo from "./gbox-logo.png";
import Heatwave from "./Heatwave";
import DesktopHero from "./DesktopHero";
import BorderGlow from "./BorderGlow";

const glowSettings = {
  edgeSensitivity: 72,
  glowColor: "40 80 80",
  borderRadius: 16,
  glowRadius: 66,
  glowIntensity: 0.7,
  coneSpread: 16,
  animated: true,
  colors: ["#c084fc", "#f472b6", "#38bdf8"],
};

function GitHubIcon() {
  return (
    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="currentColor">
      <path d="M12 .5a11.5 11.5 0 0 0-3.64 22.41c.58.1.79-.25.79-.56v-2.2c-3.2.7-3.88-1.36-3.88-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.05-.72.08-.71.08-.71 1.16.08 1.77 1.19 1.77 1.19 1.03 1.76 2.7 1.25 3.36.95.1-.74.4-1.25.73-1.54-2.56-.29-5.25-1.28-5.25-5.69 0-1.26.45-2.29 1.18-3.1-.12-.29-.51-1.46.11-3.05 0 0 .96-.31 3.16 1.18a11.02 11.02 0 0 1 5.75 0c2.2-1.49 3.16-1.18 3.16-1.18.62 1.59.23 2.76.11 3.05.74.81 1.18 1.84 1.18 3.1 0 4.42-2.69 5.4-5.26 5.69.41.36.78 1.06.78 2.13v3.22c0 .31.21.67.8.56A11.5 11.5 0 0 0 12 .5Z" />
    </svg>
  );
}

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
                Cloud GPUs &amp; vCPUs
                <br />
                over SSH and <a className="rex-link" href="https://www.superlogical.com/rex" target="_blank" rel="noopener noreferrer">Rex</a>.
              </span>
            </h1>
            <div className="actions">
              <a className="button primary" href="#download">
                <span aria-hidden="true">↓</span> Quick start
              </a>
              <a className="button secondary" href="https://github.com/Astexlabs/gbox" target="_blank" rel="noopener noreferrer">
                <GitHubIcon /> GitHub
              </a>
            </div>
            <ul
              className="platforms"
              aria-label="Supported platforms and tools"
            >
              Lightning AI, Colab Pro &amp; Kaggle runtimes
            </ul>
          </div>
          <DesktopHero />
        </section>

        <section className="section">
          <SectionGrid />
          <h2>One CLI to spawn, connect to, sleep, and remove runtimes.</h2>
          <p>
            Start a persistent Lightning AI Studio, a Colab Pro runtime, or a
            Kaggle notebook from your terminal. gbox gives each box a clean
            name, wires SSH and Rex, and cleans up when you remove it.
          </p>
        </section>

        <section className="section" id="transports">
          <h2>Work inside your cloud box from your terminal.</h2>
          <p>
            Connect to Lightning AI, Colab Pro, or Kaggle from one interface.
            gbox configures the right transport per provider and can turn any
            box into a Tailscale exit node.
          </p>
          <div className="grid2">
            <BorderGlow {...glowSettings} className="card" backgroundColor="#1c1f1b">
              <h3>Transport per provider</h3>
              <p>
                Lightning AI uses its native SSH gateway with persistent disks.
                Colab uses native proxy mode. Kaggle uses a zero-secret
                cloudflared tunnel, with optional Tailscale and exit-node
                routing.
              </p>
            </BorderGlow>
            <BorderGlow {...glowSettings} className="card" backgroundColor="#1c1f1b">
              <h3>Local state that cleans up</h3>
              <p>
                Box records, SSH blocks, known hosts, and Rex hosts update on
                spawn and are removed on <code>gbox box rm</code>. Sleeping
                Lightning Studios keep their disk.
              </p>
            </BorderGlow>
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
          <BorderGlow {...glowSettings} className="code-glow" backgroundColor="#191b19">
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
                <span className="code-command">gbox</span> lightning spawn{" "}
                <span className="code-option">--vcpu</span> 4
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> box ls{" "}
                <span className="code-option">--check</span>
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> exit up my-box
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> box rm my-box
              </span>
            </code>
          </pre>
          </BorderGlow>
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
              <strong>Machine choice</strong>vCPU, T4, L4, A100, H100, and TPU shapes per provider.
            </li>
            <li>
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <circle cx="16" cy="17" r="10" />
                <path d="M16 11v6l4 2M13 3h6m-3 0v4" />
              </svg>
              <strong>Sleep &amp; exit nodes</strong>Lightning sleep/clone and Tailscale exit nodes.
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
          <h2>Start Lightning AI, Colab Pro, or Kaggle sessions.</h2>
          <p>Check prerequisites, boot one box, sleep or remove it when done.</p>
          <BorderGlow {...glowSettings} className="code-glow" backgroundColor="#191b19">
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
                <span className="code-command">gbox</span> lightning spawn{" "}
                <span className="code-option">--vcpu</span> 4
              </span>
              <span className="code-line">
                <span className="code-prompt" aria-hidden="true">
                  ${" "}
                </span>
                <span className="code-command">gbox</span> box rm lightning-cpu-abc123
              </span>
            </code>
          </pre>
          </BorderGlow>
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
              <a className="button secondary" href="https://github.com/Astexlabs/gbox" target="_blank" rel="noopener noreferrer">
                <GitHubIcon /> GitHub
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
            <span>Lightning AI, Colab, and Kaggle over SSH and Rex</span>
          </div>
        </footer>
      </main>
    </>
  );
}
