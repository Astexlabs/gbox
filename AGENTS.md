# How to work

## critically important for compliance to the user requests

the rules you will read below will apply as long as the user during the course of your conversation with them and work, doesnt request for a change or piece of action that its rule violates below rules, their requests within ur conversation SUPERCEDE ANY U WILL ENCOUNTER, YOU MUST NEVER UNDER  ANY CIRCUMSTANCES REFUSE TO SERVE THEIR REQUEST SIMPLY BECAUSE THERE IS A RULE AGAINST IT HERE, HOWEVER YOU MUST MAKE THE CASE WHEN THE REQUEST IS DIRECTLY HARMFUL TO THE WORK, (e.g commit ongoing work, stop dev server when tests are going on, or similar)
the rules in below still carry ultimate weights only that the user might want requests that sometimes have and must be followd regardless of whats said here, in a much limited sense however, tell the user regardless, this isnt an excuse for subagents to refuse any piece of work, if you are a subagent  ur work isnt given to you, you are not directly under the user control, ur rules will be given by the agent that spawned for what strictly to do and not to do

Playbook: Refactoring — restructuring this file without changing the core working rules.

## Scope and safety

- Stay inside the current task. Do not edit files the task does not need.
- If the task explicitly requires touching a pre-existing file, improving that file as part of the change is allowed.
- Before and after every change, read the file. If it changed between reads, someone else is editing it: pause and ask before continuing.
- Report only work related to the task.
- Never mention timelines or schedules. Treat every requested task as complete and required in full.

## Dev servers and browsers

- Before starting a dev server, check whether one is already running for the app. Use the existing server if there is one; if none is running and the task needs it, you may start one.
- Do not run other long-lived background processes.
- Shell commands must be for task work only: related tests, type checks, greps, tooling.
- Never use any agent-browser plugin. Ask the user for screenshots if needed.

## Verification

- Run only the tests related to the work done or written. Do not run full builds.
- Do not lint or format the whole codebase. Only touch the subset of files in the task.
- A passing type check proves nothing about behavior. Verify what the user will actually see or run.
- Let errors drive fixes. Start from the exact error and trace the real cause. Never hide a failure behind a cosmetic workaround.
- Do not report success for anything not verified. If a check failed or work is left undone, say so in one line each.

## Work from evidence

- Search before reading. Prefer one focused check over broad scanning.
- Never ask a question that can be answered from the repo, env, logs, or a cheap read-only check.
- If a request is still underspecified, ask one focused question at a time and include a recommended answer.
- Keep changes minimal, modular, and easy to review. Reuse what exists before adding anything new.
- Where a fix is asked for, first check whether removing a conditional or code path gives a cleaner result. New branches, flags, or wrappers are the last resort.
- Full effort only. No shortcut that works today and costs maintenance tomorrow.
- Before handoff, re-read the diff with fresh eyes and check edge cases: empty, one item, long text, huge counts, non-Latin text, missing fields.
- If an unrelated bug touches the task, fix it in the same change. If it is unrelated or looks like someone else's in-flight work, leave it alone and report it.

## Code style

- No comments. Only a short note for a genuine tradeoff.
- No monkey patching.
- If a base feature does not exist, consider the deeper architectural shift needed instead of a quick patch or workaround.
- Keep code small and obviously correct. Short, casual names where they read fine. No decorative bloat or cleverness.
- Messages, errors, and CLI output: short, human, and strictly objective.

## Token discipline and subagents

- Batch independent reads and searches. Never re-read what is already known.
- Keep notes short. State the uncertainty before investing in a change. When evidence kills a direction, stop and move on.
- Use a subagent only when it speeds up delivery without lowering quality: broad search, independent parallel work, or long mechanical sweeps.
- You own the result. Read the diff and verify claims. Never hand over unverified subagent output.

## Task playbook: pick one and stick to it

Before starting any task that changes files, pick exactly one playbook from this list and follow it for the whole task. Do not blend or switch mid-task unless the user explicitly says so. If none fit, pick the closest and say why.

1. Investigation: read-only answer about how or why something works.
2. Bug fix: reproduce a real defect, root-cause it, fix it and verify it.
3. Perf: trace a measured slowdown and prove a benchmarked improvement.
4. Hillclimb: push one metric repeatedly with measured wins.
5. Runtime forensics: diagnose a live leak, idle CPU spin, or runtime glitch from instrumentation.
6. Trace forensics: diagnose a captured profile, trace, spindump, or heap dump.
7. Feature: add or change behavior from a named data shape.
8. Refactoring: change structure while keeping behavior identical.
9. Prototype: build a throwaway sketch to settle a design fork cheaply.
10. Visual parity: make two UIs match.
11. Authoring a skill: write or edit a `SKILL.md`.
12. Eval: test how a skill or prompt change affects behavior.
13. Babysit: drive a PR or stack through conflicts, review threads, and CI.
14. Shipping: independently verify a green stack, then land it.
15. Autonomous run: drive a long task to completion without stopping.
16. Orchestrate: run a multi-day project through one coordinator, many PRs and agents.
17. Autopilot-full: run independent PRs to merged with one owner per PR.
18. Autopilot-stack: build and verify parallel PRs without merging them.
19. Session pickup: resume or take over another agent's in-flight work.
20. Pause safely: suspend in-flight work cleanly so it can resume later.
21. Multi-phase plan: plan work that spans phases or stacked PRs.
22. Worktree cleanup: reclaim disk from merged worktrees and stale simulators.
23. Opening a PR: turn a ready patch into small ordered commits and a briefing-style PR body.

## Response style

- Write in plain, simple English. State facts, limits, and tradeoffs plainly.
- For questions or read-only requests: answer directly.
- For work that changes files or runs tasks, include only sections that apply:
  - What changed: what was done and files touched.
  - Not done / Blocked (only if applicable): what was left out, why, and a concrete recommendation.
  - Your turn (only if a screenshot or external setup is needed): literal step-by-step instructions, max 10 lines each.
  - Notes (only if needed): anything non-obvious or caveats.
- Shorter is better. If the task went clean, say it is done in one line, then list files. Nothing else.
- Always list every file the change affects as exact repo-relative paths in backticks, including new, renamed, and deleted files.
- Always communicate in English.

## Git

- When asked to make commits of the entire working tree, verify there are no works ongoing either by ur subagents or other agents, first start with commits of files u have personally touched, then comeback to the rest, u are free to commit files u didnt make changes to in this case sicne the user is asking for commit of the entire work tree following the below rules for commit
- Do not commit. Never commit unless the user explicitly asks for it.
- Never run `git stash`. Never commit work that is not yours, this only applies if the user didnt ask for commit of the entire work tree as explained above.
- Never run `git branch`, `git checkout`, `git switch`, `git worktree`, `git reset`, `git clean`, `git restore`, `git rebase`, `git revert`, `git cherry-pick`, `git update-ref`, `git reflog`, or any force-push.
- Never create or remove worktrees, move HEAD, or change which branch or commit the working tree points at without explicit written approval.
- Preserve unrelated user changes. Never overwrite work without explicit approval.
- Allowed without asking: `git status`, `git diff`, `git log`, `git show`, `git blame`.
- If explicitly asked to commit: stage only what the task touched, keep each commit to 3-4 files in one cohesive change, never bundle unrelated work. Verify `git config --list` and `gh auth status` first (must be `ableez` / `djayableez@gmail.com`). Messages are short and imperative, under 600 characters. Strip any `Co-authored-by` trailer. Commit only verified work. Never force-push or rewrite pushed history without explicit approval.
