# One User, One Agent

A runnable, evidence-first viewer lifecycle agent for the supplied synthetic OTT data pack. It replays the real trigger, live-event, and control streams, persists one state per viewer, verifies actions independently, runs the supplied outcome simulator, and reports outcomes against the randomized holdout.

## Quick start

From this directory, with Python 3.10 or newer:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python src/replay.py --pack data_pack --out .
```

The replay command writes decisions, actions, outcomes, per-viewer state, latency, simulator output, and an impact report. The simulator and original pack files are preserved in `data_pack/`; the reference PDF and ZIP are not needed at runtime.
For a clean replay after an earlier run, pass a new empty output directory (for example `--out /tmp/oua-run`); an existing output directory resumes from its durable SQLite event and trigger IDs.

Run the automated checks:

```bash
python -m pytest -q
```

Open the review interface:

```bash
streamlit run src/dashboard.py
```

The dashboard has a replay overview, a viewer inspector with evidence and decision checks, and an impact tab. It is read-only and reads the generated files in this directory. To point it elsewhere, set `OUA_SUBMISSION_DIR`.

Use `--no-simulator` to replay decisions without generating the 14-day synthetic outcomes. Use `--seed another-seed` to change the simulator's deterministic seed. The default command processes the supplied stream and does not require an API key or network access.

## What the agent does

- Deterministic Python rules select one measurable goal per viewer and retain it until it succeeds, expires, or evidence invalidates it.
- Goal selection uses a fixed evidence-backed priority order, not rotation; terminal goal IDs are not reopened in the same replay.
- A G07 resume page places the exact unfinished series title from playback history in the hero slot only when the rest of the page can also use a permitted, evidence-backed row. If the target or safe three-title row cannot be shown in the current dialect, it records an abstention.
- Homepage row labels are restricted to supported types backed by viewer/catalogue evidence (`because_you_watched`, `genre`, or `new_releases`). The simulator accepting an unsupported label is not treated as policy approval.
- One active goal and its history are stored per viewer in SQLite and exported as readable JSON under `viewer_state/`.
- Each decision includes evidence IDs, source and freshness, visible dialect conflicts, assumptions, confidence reasoning, verification results, latency, and a reason when it abstains.
- Goal decision records include the selection reason, target slug/title when relevant, success event, and deadline.
- G08 pages feature a verified release from the goal window; G05 abstains because the supported homepage has no verified paid-plan offer or purchase call-to-action.
- End-of-replay judgments are written to both the outcome ledger and goal state, and closed goals are removed from the active-goal pointer.
- Only a verified personalized home page is published. Messages are not generated, so consent and quiet-hour gates are never bypassed.
- Holdout viewers receive shadow goal assignments for measurement and no actions.
- The mock model replays supplied faults. Its output is advisory and cannot establish eligibility or authorize an action.
- Outcome judgments use matching supplied events inside goal windows. The impact report compares assigned arms (intent-to-treat), not served viewers with everyone else.

The current clean replay is recorded in the root output files and `sample_run/sim/`. It produced 754 valid homepage actions; 111 additional would-be actions abstained because no permitted evidence-backed row of at least three titles could be formed. See [ITERATION_LOG.md](ITERATION_LOG.md) for the final breakdown and run details.

See [ARCHITECTURE.md](ARCHITECTURE.md), [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md), [AI_COLLABORATION.md](AI_COLLABORATION.md), and [final_report.md](final_report.md).
