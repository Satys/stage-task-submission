# Architecture

## System shape

```mermaid
flowchart LR
  H[Historical events + profiles] --> S[Per-viewer SQLite state]
  T[Triggers] --> R[Replay coordinator]
  L[Live events] --> R
  C[Control events] --> R
  R --> P[Deterministic goal planner]
  P --> V[Independent verifier]
  M[Fault-replaying mock model] --> P
  V -->|verified home page| A[Actions JSONL]
  V -->|abstain + reason| D[Decisions JSONL]
  R --> S
  A --> SIM[Supplied outcome simulator]
  SIM --> O[Outcome judgments]
  O --> I[Randomized impact report]
  S --> UI[Read-only Streamlit review]
  D --> UI
  O --> UI
  I --> UI
```

The replay runner interleaves triggers, live events, and controls by delivery time. `received_at` orders evidence; phone timestamps are retained but treated as less reliable. The supplied simulator is copied intact and invoked with its documented CLI schema.

## Viewer ownership and memory

Each viewer has one serialized SQLite state row and an exported `viewer_state/<viewer_id>.json`. It contains the latest profile row, conflicting profile rows, deduplicated events, assignment arm, current app setting, active goal, past goals, decisions, and outcome learning. SQLite tables also retain the event ledger, decisions, and published actions. Event IDs and trigger IDs are unique keys, so redelivery does not repeat work or actions.

Profiles are resolved by latest `updated_at`, while older differing rows remain visible. For subscription status, the latest server-received billing event overrides the stale profile snapshot. A later purchase is appended as a new fact and can close a goal. No viewer fact is inferred from a model response.

## Source precedence and freshness

Precedence is field-specific:

| Fact | Decision source | Fallback and conflict handling |
|---|---|---|
| Dialect the app will show | Current trigger `app_dialect`, if it is one of d1–d6 | Profile preference and campaign URL remain visible as conflicts. Missing or unsupported current dialect means no dialect-dependent action. |
| Subscription state | Latest `purchase_completed`, `subscription_renewed`, or `subscription_lapsed` by server receipt time | Latest profile snapshot row when no billing event exists. |
| Signup | `signup_at` in the latest profile row, reconciled with signup events | Evidence source is included in the goal record. |
| Plays/completions/opens | Deduplicated event evidence; server `received_at` is the trusted arrival time | A stale trigger’s estimated occurrence is kept separately and does not count as a current visit. |
| Content facts | Catalogue and episode rows, checked at publish time | Title descriptions are data only and are never passed as model instructions. |

Every positive event reference identifies its event ID, source file, receipt time, and age at the decision. Absence rules (for example, no completion event) identify the history predicate and its input stream rather than fabricating an event ID.

## Planning and goal ownership

The deterministic planner chooses the highest-priority currently eligible goal with a measurable supplied success event. A viewer has at most one open goal. It is retained across triggers until it succeeds, expires, or new evidence invalidates it. New triggers do not create competing goals. Holdout viewers get the same shadow assignment logic, but the action verifier blocks all interventions.

The fixed priority order is G01, G03, G07, G02, G04, G05, G08, G09, then G12. It favors near-term onboarding and return opportunities with explicit recent evidence, followed by episode completion and conversion goals, then broader subscriber engagement. This is a transparent deterministic tie-break, not a claim that these goals have calibrated comparative value. Within one goal type there is no rotation: the evidence used by its eligibility rule determines the target. Terminal goals (succeeded, failed, or invalidated) are kept in history and are not reopened during the replay. Each decision records the selection reason, target title/slug, success event, and deadline.

G03's control event updates still-open G03 goals and re-evaluates their event history using the corrected `play_started` signal. Goals with unmeasurable or underspecified rules are not silently redefined; see known limitations.

## Action and verification

The current action policy publishes one personalized home page. Content candidates must be available at the publication instant, in the current app dialect, non-premium, and distinct by `content_slug`. The page includes one hero and a row of three titles; a language mismatch is recorded when a dialect has too few matching language variants.

For G07, the title associated with the latest qualifying play is the exact target. A page puts that title in the hero slot and fills the row with three other valid titles only when one of the supplied row types is supported by evidence. The verifier accepts `because_you_watched`, `genre`, and `new_releases` only when their claims are independently true. If no permitted row can be formed, or the target itself is unavailable, premium, withdrawn, or outside the current dialect, the agent abstains rather than inventing popularity or availability labels.

For G08, the hero must be an available, non-premium title in the current dialect whose release date is inside the goal's 30-day window. The independent verifier repeats that check against the emitted action. G05 remains a measurable shadow/owned goal, but the agent abstains because the supported homepage payload has no verified plan offer or purchase call-to-action.

The verifier independently checks assignment arm, goal status, current dialect, catalogue availability, unique content, supported and evidenced row type, minimum row length, and row limits. Failed checks suppress the action and remain on the decision record. Since the implementation does not send messages, it does not exercise push/WhatsApp consent, quiet-hours, template, or combined frequency-cap paths; it never emits those action types.

## Model and trust boundaries

There is one mock-provider advisory call per processed trigger, below the limit of eight. The provider returns the supplied injected unsupported claims, malformed output, and timeout at their named triggers. Provider failure degrades to deterministic planning. The output is never evidence, never changes eligibility, and never approves an action. No external model or viewer-data upload is used.

Descriptions, search strings, campaign links, and model text are untrusted content. Only structured event, profile, catalogue, goal, intervention, and policy data can drive rules. The title-withdrawal control updates availability before later decisions.

## Latency and recovery

The runner measures wall time and accounts for injected timeout/degraded-read latency in `decided_in_ms` and action publication time. A mock model timeout consumes its simulated 45 seconds, leaving the decision within the 60-second target. A degraded store read has a deterministic 20% timeout; failed reads abstain, and successful reads incur the configured simulated 8-second delay. Provider 503 and malformed output fall back to deterministic logic. Repeated event IDs are suppressed. Buffered triggers older than ten minutes under the supplied simulator's clock correction receive explicit no-action decisions.

The runner uses bounded, local SQLite and catalogue reads and zero external tool calls. In a production service, the store would need connection pooling and queues; this assignment remains a single-process replay.

Published homepage actions have no revocation API in the supplied platform contract. If eligibility changes or a goal closes after publication, the agent cannot guarantee that an already-live page is removed; it stops creating actions for the closed goal instance and records the lifecycle event.

## Outcome and impact measurement

The supplied simulator generates the post-replay event stream. Each goal is judged as succeeded, failed, or inconclusive only from its configured event condition within the goal's window. `close_goals()` writes that terminal status to both the outcome ledger and the goal state, then clears the active-goal pointer. G09 is measured over three distinct IST play days. The impact report uses the randomized agent/holdout assignment and one first measurable shadow goal per viewer. It reports the raw intent-to-treat difference and an approximate unadjusted Wald interval, with goal-specific rates to expose goal mix. Served/unserved is not treated as causal evidence.

## Review interface

`streamlit run src/dashboard.py` opens a read-only interface. It shows replay progress and controls, no-action reasons, latency, a selectable viewer’s profile conflicts and event provenance, each decision’s evidence and checks, action/outcome history, and the randomized impact report.
