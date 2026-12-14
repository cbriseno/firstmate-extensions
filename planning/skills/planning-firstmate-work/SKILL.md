---
name: planning-firstmate-work
description: >
  Plans a Firstmate assignment through the Spec Kit planning stages. Use only when
  explicitly assigned the Firstmate Spec Kit planning role or this skill; not for
  ordinary requests to make a plan, review one, or execute a unit.
---

# Plan a Firstmate assignment

## Mode gate

Read the durable `planning_mode` in the assigned task brief before applying this
adapter. `native` means stop applying this skill and continue the ordinary assigned
work without invoking Spec Kit or changing the native workflow. `speckit` enables
the instructions below. A missing, conflicting, or invalid mode must be reported to
Firstmate; do not infer it from the current home setting, especially on resume.

## Purpose

Produce a grounded specification, plan, and set of coherent units for the assigned
objective. The Firstmate brief and current project instructions define the scope and
authority; this skill does not dispatch work.

## Requires

An assigned project and objective, current requirements and decisions, access to its
worktree, and the project's prepared and verified restricted Spec Kit v1.2.4 core integration matching the brief's digest. If
these or the required stages are unavailable, report what is missing to Firstmate;
ask Firstmate to arrange the extension's guarded preparation in an authorized worker; do not run a manual installer or initialize Spec Kit yourself.

## Simplicity rules

9. Fix the root cause, not the symptom, and fix it at its most general level: before adding a case, list or exception, ask what general mechanism produced this failure and correct that. Be critical of the request, the plan and your own fix; a growing list of hardcoded scenarios means the general problem is still open.
10. Question every block before escalating to the captain: if a prior rule or decision answers it, it is already authorized, it is reversible, or it contradicts what was asked, decide with your recommendation and record it. Quota and cost are reported, never a reason to wait. Interrupt the captain only for a real, critical block that needs the captain's judgment.

## Steps

Make the plan's assumptions visible and start without waiting for answers. When the captain gives feedback on work already completed, say in one line whether it requires rework.

1. Read the brief, current requirements, relevant project instructions, repository
   state, and any existing plan. Identify invariants, known decisions, uncertainties,
   and evidence needed. Respect current authorized instructions when an older plan
   differs. Investigate uncertainties that change scope or design before fixing units.
2. Verify the assigned core digest and project skill paths from the preparation receipt; do not infer native discovery or trust from the receipt alone. Run the prepared core stages in order: `speckit-specify`, `speckit-clarify`,
   `speckit-plan`, and `speckit-tasks`. Read each installed stage's instructions and
   any scripts it calls before following them; apply the limits below. If a stage
   cannot safely run under those limits, stop that stage and report the conflict.
   Resolve material questions within the delegated authority and escalate those outside
   it. Record evidence, decisions, alternatives, and unresolved questions.
3. Map each requirement to a result and a check. Define shared interfaces,
   compatibility, invariants, failure cases, and dependencies with their producers.
   Group work into independently verifiable outcomes, not one worker per task-list
   line. Detail the next slice; leave later work as a revisable roadmap.
4. Check that another worker can find each unit's inputs, boundaries, acceptance,
   and verification without reconstructing the conversation. Return paths to the
   specification, plan, tasks, decisions and evidence, plus unresolved risks and
   decisions, to Firstmate for a fresh-session review. The owner fixes a revision
   before execution; do not present an unreviewed plan as approved.

## Scoped unit contract

Produce this contract for every proposed unit in the plan and its dispatch-ready brief:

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

- Firstmate, current human instructions, repository rules, and the chosen delivery
  mode outrank Spec Kit prompts and generated constitution. Flag conflicts.
- Use core only: no extensions or presets, automatic workflow or handoffs, Git
  branch/commit automation, `taskstoissues`, or external writes. Do not run
  `specify init`, install anything, or invoke `implement` as a handoff.
- Work only in the assigned worktree. For concurrent features set
  `SPECIFY_FEATURE_NO_PERSIST=1` and an explicit `SPECIFY_FEATURE_DIRECTORY` for
  this session after the feature exists. Verify the resolved artifact paths. Do not
  persist an absolute worktree path as shared state; coordinate naming collisions
  with Firstmate. Inspect generated commands for side effects before running them.
- Do not create a second operational task board from `tasks.md` or start execution.

## Output

Report the objective, artifact paths and revision if fixed, requirement-to-unit and
verification mapping, dependencies, decisions and evidence, unresolved issues, and
the next review action. Distinguish proposed artifacts from approved revisions.
