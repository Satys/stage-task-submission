# Final report

## Delivered

The replay maintains one active measurable goal per viewer, keeps terminal goals out of the active pointer, re-evaluates open goals when eligibility or corrected rules change, and records selected goal, reason, target, success event, deadline, evidence and verification results. The action policy publishes homepage actions only. It now refuses unsupported homepage row labels and abstains when it cannot assemble a permitted evidence-backed row of at least three titles.

The regression case U-02344 selects G07 for `T0901` (`yatite-roloda-d3`) in dialect d3. The target is available, but only `T0910` is another safe Romance title; `T0909` is premium and `T0912` expired before the decision. The remaining catalogue does not form another supported row type with three titles. The correct result is therefore a recorded abstention, not a page that omits the target or invents popularity. The simulator judged U-02344's G07 **FAILED** because no matching `play_started` signal for that target arrived inside the deadline, independently of the abstention.

The supplied data pack and simulator were not modified.

## Final verification

- Automated tests: **28 passed**.
- Fresh full replay: **2,679** decisions from **2,769** trigger records; **90** duplicate triggers suppressed.
- Homepage actions: **754** published and accepted by the simulator; **0** policy problems.
- Simulator: **575** personalized page-show events map to 575 distinct action IDs; **179** accepted actions had no personalized show event. It also emitted **14** non-personalized `home_page_shown` events while an agent-published page was active. The session dialect was missing in 13 events and literal `NA` in one; these are not evidence that a different valid dialect was detected. The simulator does not attach action IDs to non-personalized events, so the active page association was inferred from viewer, event and publication timestamps, the 120-minute TTL, and latest-page selection. The inferred actions are A-00169, A-00200, A-00214, A-00222, A-00268, A-00469, A-00498, A-00530, A-00558, A-00517, A-00612, A-00620, A-00687, and A-00711. Thirteen of these are distinct actions with no personalized show; A-00517 was personalized in another session. The simulator deduplicates sessions using the first event: an earlier `login_success` without dialect can take precedence over a later same-session `app_open` with dialect. The simulator wrote **31,367** events.
- Latency: p50 **5 ms**, p95 **13 ms**, maximum **45,010 ms**; zero decisions exceeded 60 seconds. The maximum includes the injected 45-second provider timeout.
- See `ITERATION_LOG.md` for the abstention breakdown and iteration-by-iteration evidence.

## Goal outcomes

The final replay judged **1,488** measurable goals: **127 succeeded**, **1,361 failed**, and **0 inconclusive**. By goal (successes/total): G01 32/110, G02 40/298, G03 1/3, G05 5/80, G07 29/911, and G08 20/86. The G07 success event must match the target series; displaying a target alone does not count.

## Impact

Among the first measurable goal for each triggered viewer, the intent-to-treat estimate was agent **61/750 (8.1%)** versus holdout **66/737 (9.0%)**, a difference of **−0.8 percentage points** (approximate unadjusted 95% Wald interval **−3.7 to +2.0 points**). This does not show uplift. The comparison uses randomized assignment, includes shadow goals for holdout viewers, and is limited to triggered viewers with a measurable selected goal. Outcomes are synthetic; the confidence interval is not adjusted for goal strata or covariates.

## Acceptance summary

| Requirement | Result | Evidence / limit |
|---|---|---|
| Viewer evidence with source/freshness and explicit conflicts | PASS | Decision records and tests cover event, profile and app-setting provenance. |
| One measurable goal, reason, deadline and signal | PASS | Deterministic fixed priority; unmeasurable/underspecified goals are excluded. |
| One active plan and lifecycle closure | PASS | Success, expiry, invalidation and G03 correction tests; terminal statuses persist. |
| Safe, evidence-backed intervention | PARTIAL | Homepage only. Supported row types are independently checked; safe catalogue sparsity causes abstention. |
| Independent eligibility, dialect, availability and duplicate checks | PASS | Verifier suppresses invalid goals and homepage content. Messaging policies are not applicable to emitted actions. |
| Latency, idempotency and failure fallback | PASS | Duplicate/late, provider timeout, malformed claim and store-timeout tests; synthetic replay only. |
| Attributable outcomes and randomized impact | PASS | Matching event/time windows and assignment-level comparison; no uplift claim. |
| CLI, durable state, mock provider, sample replay and docs | PASS | Existing CLI, SQLite state, mock provider and generated sample artifacts. |

## Remaining limitations

Homepage revocation is not available in the supplied platform contract, so content already published can remain live until its TTL after a goal closes. Message channels, production concurrency and infrastructure-level SQLite failure recovery remain out of scope. See `KNOWN_LIMITATIONS.md`.
