# Iteration log

All full runs used the supplied `data_pack` and its unchanged simulator. Each output directory was fresh. The final run is `/tmp/oua-final-acceptance-20261217c`; its artifacts are copied into this submission as the sample replay.

**Simulator page-show clarification:** In the runs below, the simulator’s `home_page_published_but_not_shown` count is a count of non-personalized `home_page_shown` events, not distinct actions. Final audit found 14 such events associated with active agent-published pages: 13 had a missing session dialect and one had literal `NA`. The simulator does not attach action IDs to these events; the inferred active action IDs are A-00169, A-00200, A-00214, A-00222, A-00268, A-00469, A-00498, A-00530, A-00558, A-00517, A-00612, A-00620, A-00687, and A-00711, reconstructed by viewer, event/publication timestamps, 120-minute TTL, and latest-page selection. These are 14 event-to-action associations but only 13 distinct never-personalized actions: A-00517 was personalized in another session. The simulator deduplicates sessions by their first event, so an earlier `login_success` with no dialect can take precedence over a later same-session `app_open` with a dialect. These records do not establish that a different valid dialect was detected.

## Iteration 1 — audit prior accepted baseline

- **Tests:** 14 passed.
- **Replay/simulator:** 2,679 decisions, 912 homepage actions; simulator accepted all 912, with 707 personalized page-show events and 14 non-personalized page-show events with missing/unsupported session dialects (clarified above), 0 policy problems and 31,409 events.
- **Evidence found:** G08 actions sometimes lacked an in-window release; G05 actions lacked a verified purchase CTA; terminal goals still appeared OPEN in persisted goal history; verifier eligibility was too shallow; catalogue prompt-injection and provenance evidence needed stronger coverage.
- **Historical 1,050-to-912 action change:** the pre-correction 1,050 run's per-decision/action artifact was not retained, so the exact 138-action split cannot be reconstructed. The 912 run had 145 G07 target-safety abstentions, which cannot alone explain a 138-action net difference; terminal-goal non-reopen behavior also changed. We do not attribute the delta more precisely than the artifacts support.
- **Change:** none in this audit iteration; findings were carried into the next iterations.

## Iteration 2 — align G08/G05 and preserve audit evidence

- **Tests:** 18 passed.
- **Replay/simulator:** 865 actions, all accepted; 669 personalized page-show events and 14 non-personalized page-show events with missing/unsupported session dialects (clarified above), 0 policy problems and 31,397 events.
- **Changes:** G08 pages require an in-window release; G05 abstains without a verified offer/CTA; records include history absence predicates and profile conflict resolution.
- **Remaining observed issue:** terminal goal object statuses did not match their outcomes.

## Iteration 3 — close terminal goals consistently

- **Tests:** 21 passed.
- **Replay/simulator:** 865 actions, same simulator acceptance and 31,397 events.
- **Changes:** success, failure and inconclusive outcomes now close the persisted goal and clear the active pointer; terminal IDs are not reopened. Added lifecycle status coverage.

## Iteration 4 — independently verify action eligibility

- **Tests:** 25 passed.
- **Replay/simulator:** 865 actions, all accepted, 0 simulator policy problems.
- **Changes:** verifier rechecks actual eligibility, supported signal, premium status, row limits, resume/release constraints and duplicate triggers. Replay passes episode evidence into verification. Invalid actions are suppressed.

## Iteration 5 — correct rule provenance and adversarial evidence tests

- **Tests:** 26 passed.
- **Replay/simulator:** 865 actions, 669 personalized page-show events and 14 non-personalized page-show events with missing/unsupported session dialects (clarified above), 0 policy problems and 31,397 events.
- **Changes:** G03 goals created after correction record and verify the corrected rule version and signal; injection test uses the supplied malicious catalogue style. Existing unsupported model claims remain advisory and ignored.
- **Audit:** p50 4 ms, p95 13 ms, max 45,009 ms. Maximum includes the injected 45-second provider timeout; no decision exceeded 60 seconds.

## Iteration 6 — only publish supported homepage row claims

- **Tests:** 28 passed.
- **Evidence:** the supplied intervention contract permits `next_episode`, `because_you_watched`, `popular_in_dialect`, `new_releases`, and `genre`. Popularity is not supplied as evidence. A neutral availability label is also unsupported. The simulator accepts unknown labels, so its acceptance alone does not validate that label.
- **Changes:** planner and independent verifier now publish only evidence-backed `because_you_watched`, `genre`, or `new_releases` rows. When no permitted row with at least three safe titles exists, the replay abstains with a reason. Regression covers catalogue sparsity and U-02344.
- **U-02344:** exact G07 target `T0901` is available in d3. The other safe Romance title is `T0910`; `T0909` is premium and `T0912` is expired. Other candidates cannot form a permitted evidence-backed row of three, so all six G07 decision attempts abstain instead of omitting the target or asserting unsupported popularity.
- **Replay:** 2,679 decisions; 754 actions; 90 duplicate triggers suppressed; 0 simulator policy problems. Simulator accepted all 754, associated 575 unique action IDs with personalized page-show events, and wrote 31,367 events. Another 179 accepted actions had no personalized page-show event. Fourteen additional non-personalized page-show events are associated with active pages as detailed above; they are events, not 14 distinct never-personalized actions.
- **Latency:** p50 5 ms, p95 13 ms, max 45,010 ms, no decision over 60 seconds.
- **Conclusion:** stop here. Remaining gaps are documented scope and platform limits; no further iteration is justified by evidence.

## Final abstention breakdown

There were 1,925 `NO_ACTION` decisions among 2,679 processed triggers. Categories are mutually exclusive by the recorded reason:

| Reason | Decisions |
|---|---:|
| Randomized holdout protection | 1,090 |
| Stale trigger | 424 |
| G07 target unavailable, withdrawn, premium, or wrong dialect | 145 |
| Missing or unsupported current app dialect | 89 |
| No permitted evidence-backed three-title row (including G07 target row) | 111 |
| G05 lacks a verified paid-plan offer/CTA | 46 |
| No measurable eligible goal | 11 |
| No safe G08 release in the goal window | 5 |
| Injected store read timeout | 3 |
| Fewer than four verified titles | 1 |
| **Total** | **1,925** |

Provider failures, timeout, malformed output and unsupported model claims did not themselves force unsafe action; deterministic fallback proceeded where evidence allowed it.

## Outcomes and randomized estimate

- **Goal judgments:** 127 succeeded, 1,361 failed, 0 inconclusive (1,488 total). By goal (successes/total): G01 32/110, G02 40/298, G03 1/3, G05 5/80, G07 29/911, G08 20/86.
- **Impact:** agent 61/750 (8.1%) versus holdout 66/737 (9.0%); intent-to-treat difference −0.8 percentage points, approximate unadjusted 95% Wald interval −3.7 to +2.0 points. No uplift claim is supported.

The pointwise goal breakdown and current impact report are in `outcomes.jsonl` and `impact_report.md`; the estimate is limited to triggered viewers with a measurable first selected goal, and the simulator outcomes are synthetic.
