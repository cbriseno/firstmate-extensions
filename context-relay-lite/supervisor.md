# Supervisor relay

The current manual procedure is:

1. At the context threshold, finish the current operation and update the handoff with current responsibilities, pending work, notification policy and the exact command for starting vigilance.
2. Open a sibling Herdr pane in the supervisor directory and start the same harness, model and effort, instructing it to read that handoff and take over supervision.
3. Read the new pane and answer authorized startup dialogs; keep the old supervisor and its vigilance running until the successor is actually watching.
4. The successor starts its vigilance, verifies it is running, and confirms readiness to the outgoing supervisor.
5. The outgoing supervisor verifies the successor vigilance, stops its own vigilance, appends the relay to the handoff and closes only its own pane.

This procedure comes from the supervisor's existing handoff rule; it needs no Firstmate primary lock or session-start command.
Implementation reuses `relay-check` for step 1 and `relay` for steps 2-5.
The command headers own invocation details.

## Enable a supervisor

Register `relay-check --supervisor "$SUPERVISOR_HOME"` as its native Stop hook, using the supervisor cwd as the home.
The hook returns the same measured thresholds and exit semantics as the primary checker, with role `supervisor`.
Configure `thresholds.supervisor.claude` and/or `thresholds.supervisor.codex` in that home's `config/relay-lite.json`; token, percentage and exact-model limits follow the [existing configuration contract](../README.md#minimal-relay).
Missing supervisor limits are disabled, and the primary's scalar fallback never enables them.
`FM_TASK_ID` still selects worker even if `--supervisor` is passed; calls outside the declared home are skipped.
`relay-check --json --supervisor "$SUPERVISOR_HOME"` inspects the same hook payload without requesting a relay.

When the hook requests a relay, follow the manual procedure above, using `relay --supervisor` from the outgoing supervisor's pane with its current harness, model, explicit effort, updated handoff path and actual vigilance PID.
In direct mode, start vigilance and run `relay --ready` in the host context outside any tool sandbox, so the outgoing supervisor can see the actual host PID.
The successor confirms only after starting its own vigilance; the outgoing command verifies that PID and its process start still match the readiness mark and differ from its own, then verifies its original vigilance PID and process start again before stopping the old vigilance and closing the old pane.
When startup needs attention, answer only authorized dialogs and resume the exact printed `--watch-supervisor` command; never launch another successor to retry.
A login or a startup blocked for 60 seconds keeps the old supervisor alive and uses the notification policy in the handoff.
## Official overseer (Firstmate installations)

When the supervisor directory was prepared by Firstmate's `fm-overseer.sh setup`, it holds `firstmate-home` (the Firstmate home it oversees) and loads the overseer contract natively. In that layout:

- Set the limit in the Firstmate home's `config/overseer` as `relay_tokens=N` (a positive whole number; `0` disables). It overrides `thresholds.supervisor` and needs no `config/relay-lite.json` in the supervisor directory. A value that is not a whole number reports `unknown` instead of relaying. Firstmate's `fm-overseer.sh` must accept the `relay_tokens` key before you set it.
- The successor prompt is written in the installation language (`FM_LANGUAGE`, else `config/language` of that home; `es` or `es-*` is Spanish, anything else English) and tells it to follow the contract its directory loads.
- With the installation's `state/overseer/handoff.md`, run `bin/fm-overseer.sh relay-ready <start file>` once as the successor's first native background command. It transfers the session record to the successor, starts the watch, and confirms readiness with the watch PID.
  The successor starts with the same Firstmate directories and relay executable, which its later watch commands also use. The outgoing pane stays open until the successor drains its native wakes, or, with a Firstmate older than `transfer-ack --drained`, until it acknowledges them.
- The handoff must hold only current state and be at most 4096 bytes; `relay --supervisor` refuses a larger one. The relay log line goes to `relay-history.md` beside the handoff, never into it.
- The outgoing vigilance may be `-` or a PID that already exited (for example after a `RELAY` exit): the relay then signals nothing and still closes the old pane once the successor confirms.

This is an opt-in extension; installation alone changes neither the supervisor's files nor its hooks or running processes.

Live acceptance with Claude automatic mode passed in an isolated laboratory on 2026-11-17; see the [live results and verification limits](tests/supervisor-live.md). Installed runtime and permanent hook activation are separate checks.

The launch lock records its owner PID and process start in UTC. Waiting is bounded by `RELAY_LOCK_WAIT_SECONDS` (default 10). Successful relay removes its start mark and launch record. The printed supervisor watch command carries the original vigilance start. Keep that argument unchanged when resuming. A verified native consent request for the launch command triggers the home’s primary action and configured notice. Without a verified request, an unstarted official overseer gets a startup check at 60 seconds, deferred while the successor's first turn visibly runs, up to `RELAY_START_SECONDS` (default 600). Once startup begins, the readiness window uses `RELAY_WAIT_SECONDS` (default 30).
