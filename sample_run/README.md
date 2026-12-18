# Sample replay

The root-level `decisions.jsonl`, `actions.jsonl`, and `outcomes.jsonl` are the sample run's machine-readable outputs. `sim/` contains the original simulator's `outcome_events.jsonl` and `simulator_report.json`. `latency_report.json`, `impact_report.md`, and `replay_report.json` summarize timing, randomized impact, and injected replay controls.

Replay with the same deterministic seed using `python src/replay.py --pack data_pack --out . --seed oua-practice` from the submission directory.
