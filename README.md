# Firstmate Extensions 0.1.0

Optional extensions for [Firstmate](https://github.com/cbriseno/firstmate): scoped Spec Kit planning and a minimal Claude context relay. Cloning this repository activates nothing.

## Installation

Python 3.9+, Git and Bash are required. Install the runtime and planning skills with:

```sh
bin/fm-extension install --home "$FIRSTMATE_HOME" --harness claude
bin/fm-extension doctor --home "$FIRSTMATE_HOME"
bin/fm-extension planning status --home "$FIRSTMATE_HOME"
```

The runtime is installed under `$XDG_DATA_HOME/firstmate-extensions/runtime` (or the default local user data directory). Run `install` again from an updated checkout, with the same `--home` and `--harness`, to upgrade the runtime in place: it keeps the configured planning language unless `--language` is given, and refuses when an installed file matches neither the recorded release nor the checkout. Planning skills are installed for both harnesses. Use `bin/fm-extension uninstall` to remove the managed runtime and restore previous skills. See [Planning](planning/README.md) and its [settings contract](planning/settings-contract.md).

The doctor verifies the installed files against the installation record before comparing them with the distribution files in the source checkout. New installs record the source path. For an older installation, run the updated doctor from the checkout used to install it. The installed doctor can compare files when its installation record identifies an available source.

The doctor reports the comparison as `runtime_comparison.status` in JSON. The values are `not_installed`, `source_unavailable`, `current`, and `drifted`. A `drifted` result keeps `installed: true` and includes the code `installed_runtime_drift`, the source path, and a map of changed paths to their installed and source SHA-256 hashes. A missing file has a null hash. The result also includes a fingerprint that stays the same for the same paths and hash pairs. Drift adds a warning and preserves the exit status for the existing prerequisite and integrity checks.

## Minimal relay

The relay replaces a Firstmate primary (Claude or Codex) with a fresh session of the same harness, model and effort, in four steps the primary performs itself:

1. run `/stow`;
2. open a sibling Herdr pane;
3. start the same harness there with the instruction to take the firstmate role;
4. keep the outgoing pane until the successor has acquired the lock, completed session start, and armed its own watcher continuity.

With authority to open a successor, run steps 2-4 from inside the primary's Herdr pane using `context-relay-lite/relay --launch "$FIRSTMATE_HOME" <claude|codex> <model|-> <effort|->`. Use `-` to keep the target harness's default. Update callers of the previous positional launch command when upgrading.
To verify or continue an existing relay, use its original `--watch` command with the recorded marker and pane. If the attempt expired or the destination changed, get separate authority before running `--launch` again. Give any native consent in the panel that requests it.
The first command marks that the successor started waiting, then runs `bin/fm-lock.sh wait-release`.
Run `--launch` as an ordinary foreground command of the outgoing primary. Avoid pipelines and retain the exit status of the launcher itself.
Each new primary attempt replaces the current status in `state/.relay-status.json`. The previous close log moves to `state/.relay-close.previous.log`.
Run `context-relay-lite/relay --status "$FIRSTMATE_HOME" START_FILE` with the start file printed for this attempt to check it independently of display filters. The record includes the exact watch command and separates the launch exit, transfer, session start, first verified Stop, wake acknowledgement, and retirement.
The status command returns 1 for an unmatched, abandoned or blocked attempt, 75 for pending verification, and 0 for verified retirement with the matching owner. A successful transfer ends the outgoing primary's role while the successor finishes the remaining checks. A pending drain alone leaves the old pane intact.
Upgrade the Firstmate core and extension together to record the first Stop. A native permission prompt still requires the appropriate consent in its own pane.
For homes with native transfer, update Firstmate to support `bin/fm-lock.sh transfer --check-owner` before upgrading the relay.
The launcher checks the session lock owner and its process start time before opening a pane. A foreground helper can exit without invalidating that identity. Resuming an existing attempt with `--watch` remains available after ownership changes.
The pane receives a short command for a private, single-use launcher. Dispatch confirmation is separate from the successor's lock wait. If confirmation is missing, inspect the recorded pane and continue the same attempt. Do not open another successor.
The managed launcher reads the target home's `config/claude-permission-mode`. If your device policy allows automatic approvals, the value `auto` selects Claude's `--permission-mode auto`. With no configured mode Claude uses its own policy and may request approval. A relay never enables automatic approval on its own.
With a compatible Firstmate, the outgoing observer requests native transfer to that same live successor.
A manual relay retains both panes when transfer is refused or unavailable.
Before closing, the relay verifies the successor's lock, startup, watchdog, and native wake proof.
Wakes held by a pause stay queued.
If the outgoing observation ends after transfer, rerun the printed `--watch` command from the lock-owning successor.
For a native shared Codex release bound to that same relay by Firstmate, append `--release-receipt /absolute/path/to/outgoing-retired.json` to the printed command. The bound release must have its own native wake proof, and the outgoing pane must still contain the primary that launched the relay.
When the relay sees the native consent prompt for the launch command, it records a primary action and routes one notice through the configured notification command and quiet hours. An unstarted successor without a verified prompt gets a startup check after 60 seconds. The relay retains the command with the attempt and prints the successor screen and exact `--watch` command. Give any required one-time consent in that pane and continue the same attempt.
Register `context-relay-lite/relay-check "$FIRSTMATE_HOME"` as a Claude or Codex Stop hook to check the latest model call.
Register it as `relay-check --auto 840 "$FIRSTMATE_HOME"` with a hook timeout above 840 seconds (900) to have the hook relay the primary itself at the end of the turn that crosses the threshold, with no step from the outgoing model.
It acts only inside the process tree that owns the Firstmate session lock and inside Herdr; elsewhere the model is asked as before.
The successor uses `config/primary-model` and `config/primary-effort` when present, with the transcript model and the harness's default effort as fallbacks.
An incomplete automatic attempt writes `state/relay-auto.<owner-pid>.log`.
If startup or readiness expires while the original pane still owns the session lock, the relay closes the failed successor's pane and reaps its recorded process tree, including any private app-server.
The next threshold Stop can launch a new successor after an expired attempt is retired.
Earlier failures such as a command that exits before marking startup retain the 120-second retry interval.
The checker reads `config/relay-lite.json`; the existing `{"threshold_tokens": 250000}` remains effective for both primary harnesses when no per-harness token value is set.
`context-relay-lite/relay-migrate "$FIRSTMATE_HOME"` keeps that scalar as the primary fallback, sets worker values to zero, retains other fields and copies the previous relay-lite file to `relay-lite.json.before-migration`.
It also archives the contents of `config/context-relay.json` and `config/umbrales-relevo` under the informational `legacy` key and leaves those files in place for existing readers.
Compaction predicates, model-specific values and old conditional thresholds cannot be converted into equivalent independent limits automatically, so the archived values do not activate thresholds.
Migration does not install hooks or activate workers.

The configuration contract is:

```json
{"thresholds": {
  "primary": {"codex": {"percent": 0, "tokens": 250000}, "claude": {"percent": 0, "tokens": 250000}},
  "worker":  {"codex": {"percent": 0, "tokens": 0}, "claude": {"percent": 0, "tokens": 0}}
}}
```

Each pair is independent: `0` disables that axis, and reaching either enabled limit triggers the hook.
Missing worker values are disabled; a missing primary token value falls back to the scalar.
These numbers illustrate a migration, not recommended defaults; worker thresholds require a pilot and Claude calibration.
The checker uses the latest input and cache tokens and a window reported for the current model, never a model-name guess.
Codex transcript token-count events include the window when available; if a producer has another actual window measurement it may include `"context_window":{"model":"MODEL_ID","tokens":N}` in the hook payload, which is accepted only when the transcript identifies that same model.
Claude integrations may supply the native statusline JSON as `statusline` in that payload.
Its `context_window.context_window_size` is accepted only with a session id, the same transcript path and matching `model.id`; usage still comes from the latest transcript call.
Firstmate captures that JSON through a per-launch statusline wrapper while preserving the configured display.
Each harness pair may additionally contain `models`, keyed by exact measured model id, whose `tokens` and/or `percent` override that pair for the current model.
For example, `"claude":{"tokens":0,"percent":0,"models":{"claude-opus-5-5":{"tokens":250000}}}` enables only that calibrated model.
Unlisted models retain the pair's limits, so keeping the pair disabled avoids applying a calibration to unknown models.
Without a window, percentage is unknown and the token limit still applies; without usage both are unknown.
A model change invalidates an earlier measurement.

For integrations, `relay-check --json "$FIRSTMATE_HOME"` consumes the same hook payload on stdin and returns `relay-lite.check.v1` JSON with `role`, `harness`, `model`, `used_tokens`, `window_tokens`, `percent_used`, `threshold_tokens`, `threshold_percent`, `reached` (the triggered axes), `state` (`reached`, `below`, `unknown`, or `skipped`) and `reason`.
Unknown numeric values are JSON null; a missing window sets `reason` to `window_unavailable` and state to `unknown` unless a token limit was reached.
`FM_TASK_ID` selects worker.
For a primary whose shell has left its Firstmate home, the checker verifies the session lock belongs to a process in the hook's ancestry.
Without `--json`, a reached primary or supervisor limit exits 2 with an instruction on stderr and all other results exit 0, as required by the Stop hook; `stop_hook_active` is skipped.
A worker in hook mode always exits 0 and prints nothing: Firstmate's integrated relay reads the same check with `--json` and delivers the handoff request through the worker's inbox, and Firstmate owns hook registration, relaunch and notification to the primary.
The primary uses the existing `/relay` skill.
Installation does not configure hooks; Codex asks once to trust a new hook.

For the captain's supervisor, see the [manual procedure and opt-in setup](context-relay-lite/supervisor.md).

## License

MIT; see [LICENSE](LICENSE), [NOTICE](NOTICE), and [Spec Kit's license](vendor/spec-kit/1.2.4/LICENSE).

## Maintaining a local installation

Use one repository with `main` for shared fixes and `local` for private settings and evidence.

1. Check out `main`, make the shared fix, run the affected local checks and commit.
   Keep installation values configurable with empty defaults; retain private values only on `local`.
2. Publish only `main` to the public repository through the existing publication gate.
   Audit the exact destination and ref before publishing.
3. Check out `local`, run `git rebase main` and repeat the affected checks.
   Existing hooks keep their checkout paths and receive the same shared fix.
