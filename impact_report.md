# Randomized holdout impact report

Primary estimate is intent-to-treat by the randomized replay arm, among triggered viewers with a measurable selected goal. Each viewer contributes their first selected goal, including a shadow goal for holdout viewers. Outcomes require a matching event in that goal's time window.

| Arm | Viewers | Goal successes | Rate |
|---|---:|---:|---:|
| agent | 750 | 61 | 8.1% |
| holdout | 737 | 66 | 9.0% |

**Intent-to-treat difference (agent − holdout): -0.8%** (approximate 95% interval -3.7% to +2.0%; unadjusted Wald interval).

## By selected goal

| Goal | Agent n / success rate | Holdout n / success rate |
|---|---:|---:|
| G01 (first_play_24h) | 59 / 28.8% | 51 / 29.4% |
| G02 (first_full_episode_3d) | 155 / 14.8% | 143 / 11.9% |
| G03 (second_day_return_2d) | 1 / 0.0% | 2 / 50.0% |
| G05 (first_paid_7d) | 36 / 5.6% | 44 / 6.8% |
| G07 (resume_series_3d) | 458 / 1.7% | 453 / 4.6% |
| G08 (try_new_release_7d) | 41 / 26.8% | 44 / 20.5% |

## Interpretation

Assignment is randomized, so assignment-level intent-to-treat is the causal comparison. Served versus unserved is selected after assignment and strongly favors viewers the system chose to serve. The pilot summary's 40.1% versus 17.7% comparison therefore does not establish uplift; the pilot's randomized treatment and holdout rates were 18.25% and 19.56% in the supplied rows.

The replay estimate is limited to users who triggered and had a measurable goal. Goal-stratified rates are included because goals have different baseline difficulty. No claim is made from click-through or simulator-generated correlation alone.
