# Changelog

## Unreleased

- Primary relay: the successor's detached closer now finishes the relay. Detaching reparented it, so the watch no longer saw that the lock owner had started it and kept the outgoing pane open. The closer records the owner's identity before it detaches, and the watch accepts only that exact identity.
- Primary relay: the successor closes the outgoing pane once its first wake drain has run, instead of waiting until it acknowledges every presented wake. This needs a Firstmate whose `fm-lock.sh transfer-ack` takes `--drained`; older installs keep the acknowledgement wait. The retired session cannot drain, and unacknowledged wakes stay queued.
- Primary relay: the successor waits for the live owner recorded in the session lock (`fm-lock.sh wait-release`) instead of the pane's foreground process, so a different live holder no longer makes startup refuse at once; on timeout it names the owner and the safe recovery. Older Firstmate installs without `wait-release` keep the previous wait.
- Supervisor relay for Firstmate's overseer: limit from `relay_tokens` in the home's `config/overseer`, successor prompt in the installation language pointing at its contract, outgoing vigilance may already be finished, handoff capped at 4096 bytes with the relay log in `relay-history.md`.

## 0.1.0

- Initial independent distribution of optional Firstmate extensions.
- Context measurement, warning, assisted relay and explicitly authorized automatic relay.
- Automatic relay defaults off and has an immediate kill switch.
- Scoped planning preferences and offline restricted Spec Kit 1.2.4 preparation.
- Guided installation, diagnostics, reversible removal and clean-clone scenarios.
- Python 3.9+. Linux tested; on macOS planning and the relay (with Herdr) are expected to work but are not live-tested; clean-room checks are Linux-only. Native discovery and activation require separate checks.
