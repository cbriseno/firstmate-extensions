---
name: reviewing-firstmate-plan
description: >
  Reviews a Firstmate Spec Kit plan against its requirements in a fresh session. Use
  only when explicitly assigned that independent plan review or this skill; not for
  ordinary code review, planning, or executing a unit.
---

# Review a Firstmate plan

## Mode gate

Read the durable `planning_mode` in the assigned task brief before applying this
adapter. `native` means stop applying this skill and continue the ordinary assigned
work without invoking Spec Kit or changing the native workflow. `speckit` enables
the instructions below. A missing, conflicting, or invalid mode must be reported to
Firstmate; do not infer it from the current home setting, especially on resume.

## Purpose

Challenge the proposed plan using its actual source requirements and repository
context, and give Firstmate actionable findings before units are assigned.

## Requires

A fresh session separate from the planner; the objective, current requirements,
decisions and invariants; accessible specification, plan and tasks at the supplied
revision; and the prepared, verified restricted Spec Kit v1.2.4 core analyze stage matching the brief's digest. If freshness,
a source, revision, or the stage cannot be verified, report the gap to Firstmate;
do not claim an independent or complete review. Do not install or initialize it.

## Simplicity rules

9. Fix the root cause, not the symptom, and fix it at its most general level: before adding a case, list or exception, ask what general mechanism produced this failure and correct that. Be critical of the request, the plan and your own fix; a growing list of hardcoded scenarios means the general problem is still open.
10. Question every block before escalating to the captain: if a prior rule or decision answers it, it is already authorized, it is reversible, or it contradicts what was asked, decide with your recommendation and record it. Quota and cost are reported, never a reason to wait. Interrupt the captain only for a real, critical block that needs the captain's judgment.

## Steps

1. Read the assignment and source requirements independently of the plan, then inspect
   the supplied `spec.md`, `plan.md`, `tasks.md`, decisions, and relevant repository
   evidence at the identified revision. Check that the references resolve to the
   intended content; report missing or changed sources.
2. Read the installed `speckit-analyze` instructions and any scripts it calls before
   applying them. Run the core analysis only within the limits below; report a
   conflict that prevents safe analysis instead of following the conflicting step.
3. Check each item against evidence:
   - Does the plan resolve the general problem and its root cause, or only this case?
   - Does the plan wait for quota or cost? Such waits are not allowed; report quota and cost instead.
   - Every current requirement has a responsible unit and sufficient verification.
   - Relevant global invariants, integration, compatibility and failure cases are
     included in acceptance.
   - Each dependency has a real input and identified producer or source; there are
     no cycles or unconnected interfaces. Shared contracts are defined and reviewed.
   - The pieces form a verifiable end-to-end result, not merely separate files.
   - Each worker has accessible, current sources, scope, decisions and criteria;
     no unit depends on reconstructing the chat or settling an open architecture.
   - Assumptions are supported; omissions, contradictions, unauthorized scope cuts,
     and invented decisions are identified.
4. Return findings with severity, affected requirement and artifact location,
   evidence, impact, and a concrete correction. Identify checks with insufficient
   evidence. Firstmate coordinates correction and any bounded re-review; do not
   silently fix or approve the plan yourself.

## Scoped unit contract

Treat any missing or unsupported part of this contract as a finding before dispatch:

Each implementation unit must be launchable with `Dispatch category: scoped` and
an explicit class chosen for its actual work under Firstmate's classification rules.
Its standalone brief must contain these exact level-two headings, each with concrete
content:

- `## Failing tests`: reproducible tests or checks, commands and expected failure
  before the change; if these cannot be specified, report the gap for resolution
  before dispatch rather than inventing a test.
- `## Files`: owned paths and boundaries; identify shared interfaces and producers.
- `## Done criterion`: observable acceptance criteria mapped to requirements, with
  verification and evidence sufficient to close the unit.

Emit each unit as its own standalone file or block, with no nested triple fences.
For a block, place its boundaries outside the brief text; do not wrap the whole brief
in a code fence. Code examples inside a brief may use ordinary fences, but the required
headings must be outside those fences. Its required headings must begin at the start of
their own lines with exactly
`## `, not a deeper heading level. Put `Dispatch category: scoped` and the unit's
explicit class in that brief itself. Before dispatch, inspect each complete brief for
nonempty content under all three headings, its category and class, and an integration
sequence naming rebase, gates and merge. A missing or contradictory field is a finding
to resolve, not a dispatch-ready unit. Never present test names, functions, or line numbers
as existing facts without verifying them against the source. List unverified details as
unresolved evidence, and resolve any material gap before dispatch; do not invent facts
about existing tests or interfaces.

Plan independent parallel units with disjoint files or fixed contracts agreed before
parallel work; sequence any unresolved shared dependency. Assign one worker per unit,
with no separate tester worker: that worker owns implementation and its checks.
Specify a deterministic integration order, including rebase, gates, and merge under
the existing delivery authority; do not imply that a unit may merge itself.

## Rules

Firstmate and repository instructions outrank Spec Kit prompts. Use core only;
no extensions, presets, automatic workflow or handoffs, Git/branch/commit automation,
`taskstoissues`, or external writes. Do not run `specify init`, install anything, or
start implementation. For concurrent features use `SPECIFY_FEATURE_NO_PERSIST=1`
and an explicit `SPECIFY_FEATURE_DIRECTORY`; verify paths and do not persist an
absolute worktree path as shared state. Inspect scripts for side effects before use.

## Output

Identify the plan by repository, commit and paths, the sources reviewed, findings
and checklist results, limitations, and recommended next action. Say explicitly when
no findings were found without claiming checks that could not be performed.
