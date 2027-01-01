"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

const command = "curl -fsSL https://gbox.astexlabs.com/install.sh | sh";

async function copyText(text: string, message: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(message, { id: "copy" });
    return true;
  } catch {
    toast.error("Couldn't copy. Select the command and copy it.", { id: "copy" });
    return false;
  }
}

const copyInstall = () => copyText(command, "Install command copied");

function Shine({ run, text }: { run: number; text: string }) {
  if (!run) return null;
  return (
    <span key={run} className="code-shine" aria-hidden="true">
      {text}
    </span>
  );
}

export function InstallButton() {
  return (
    <button type="button" className="button primary" onClick={copyInstall}>
      <span aria-hidden="true">↓</span> Install
    </button>
  );
}

export function InstallCommand() {
  const [copied, setCopied] = useState(false);
  const [shine, setShine] = useState(0);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    setShine((n) => n + 1);
    clearTimeout(timer.current);
    const ok = await copyInstall();
    setCopied(ok);
    if (ok) timer.current = setTimeout(() => setCopied(false), 2000);
  }

  return (
    <button
      type="button"
      className="install-command"
      onClick={copy}
      aria-label={`Copy install command: ${command}`}
    >
      <code>
        <span className="code-prompt">$ </span>
        <span className="code-command">curl</span>{" "}
        <span className="code-option">-fsSL</span>{" "}
        https://gbox.astexlabs.com/install.sh | sh
        <Shine run={shine} text={`$ ${command}`} />
      </code>
      <svg className={copied ? "is-copied" : undefined} viewBox="0 0 24 24" aria-hidden="true">
        {copied ? (
          <path d="m5 12.5 4.5 4.5L19 7.5" />
        ) : (
          <>
            <rect x="9" y="9" width="11" height="11" rx="2.5" />
            <path d="M5.5 15A1.5 1.5 0 0 1 4 13.5v-7A2.5 2.5 0 0 1 6.5 4h7A1.5 1.5 0 0 1 15 5.5" />
          </>
        )}
      </svg>
    </button>
  );
}

export function CodeLine({ args }: { args: string }) {
  const [shine, setShine] = useState(0);
  const text = `gbox ${args}`;

  function copy() {
    setShine((n) => n + 1);
    copyText(text, "Command copied");
  }

  return (
    <button type="button" className="code-line" onClick={copy} aria-label={`Copy command: ${text}`}>
      <span className="code-text">
        <span className="code-prompt">$ </span>
        <span className="code-command">gbox</span>
        {args.split(" ").map((arg, i) => (
          <span key={i} className={arg.startsWith("--") ? "code-option" : undefined}>
            {` ${arg}`}
          </span>
        ))}
        <Shine run={shine} text={`$ ${text}`} />
      </span>
    </button>
  );
}
