"""Read-only Streamlit interface for reviewing a replay and individual decisions."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(os.environ.get("OUA_SUBMISSION_DIR", Path(__file__).resolve().parents[1])).resolve()


def jsonl(path: Path):
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def json_file(path: Path, fallback=None):
    if not path.exists():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


st.set_page_config(page_title="One User, One Agent | Review", page_icon="🎬", layout="wide")
st.title("One User, One Agent")
st.caption("Replay review console · evidence, decisions, safeguards, outcomes, and randomized impact")

decisions = jsonl(ROOT / "decisions.jsonl")
actions = jsonl(ROOT / "actions.jsonl")
outcomes = jsonl(ROOT / "outcomes.jsonl")
latency = json_file(ROOT / "latency_report.json", {})
replay = json_file(ROOT / "replay_report.json", {})
impact = (ROOT / "impact_report.md").read_text(encoding="utf-8") if (ROOT / "impact_report.md").exists() else "Run the replay to generate an impact report."

if not decisions:
    st.info("No replay output is available yet. From the submission folder, run `python src/replay.py`.")
    st.stop()

published = sum(d.get("action") == "HOME_PAGE" for d in decisions)
no_action = len(decisions) - published
holdout_count = sum("holdout" in (d.get("no_action_reason") or "") for d in decisions)
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Decisions", f"{len(decisions):,}")
c2.metric("Home pages published", f"{published:,}")
c3.metric("No action", f"{no_action:,}")
c4.metric("Holdout decisions", f"{holdout_count:,}")
c5.metric("p95 decision time", f"{latency.get('p95_ms', '—')} ms")

tab_replay, tab_viewer, tab_impact = st.tabs(["Replay overview", "Viewer inspector", "Impact & methodology"])

with tab_replay:
    st.subheader("Replay progress and controls")
    rep = replay.get("counters", {})
    total = replay.get("triggers_in_pack", len(decisions))
    processed = rep.get("triggers_processed", len(decisions)) + rep.get("duplicate_triggers_suppressed", 0)
    st.progress(min(1.0, processed / total) if total else 0.0,
                text=f"{processed:,} of {total:,} trigger records handled")
    st.json({"controls_seen": replay.get("control_events_in_pack", 0),
             "model_calls": replay.get("model_calls", 0),
             "replay_counters": rep, "latency": latency})
    st.subheader("Recent decisions")
    recent = [{"decision": d["decision_id"], "viewer": d["viewer_id"],
               "delivered": d["trigger"].get("deliver_at"),
               "goal": (d.get("goal") or {}).get("id"), "action": d["action"],
               "dialect": (d.get("dialect") or {}).get("used"),
               "reason": d.get("no_action_reason"), "ms": d.get("decided_in_ms")}
              for d in decisions[-100:]]
    st.dataframe(pd.DataFrame(recent), width="stretch", hide_index=True)
    st.subheader("No-action reasons")
    reasons = pd.Series([d.get("no_action_reason") or "published" for d in decisions]).value_counts()
    st.bar_chart(reasons)

with tab_viewer:
    st.subheader("Inspect one viewer")
    viewer_ids = sorted({d["viewer_id"] for d in decisions})
    selected = st.selectbox("Viewer ID", viewer_ids, index=0)
    state = json_file(ROOT / "viewer_state" / f"{selected}.json", {})
    viewer_decisions = [d for d in decisions if d["viewer_id"] == selected]
    viewer_actions = [a for a in actions if a["user_id"] == selected]
    viewer_outcomes = [o for o in outcomes if o["viewer_id"] == selected]
    col_a, col_b, col_c = st.columns(3)
    col_a.metric("Assignment", state.get("arm", "unknown"))
    col_b.metric("Decisions", len(viewer_decisions))
    col_c.metric("Published actions", len(viewer_actions))
    st.markdown("#### Profile snapshot and conflicts")
    st.json({"chosen_profile_row": state.get("profile"),
             "other_profile_rows": state.get("profile_conflicts", []),
             "last_app_setting": state.get("last_app_setting"),
             "message_opt_outs": state.get("opt_out_channels", [])})
    st.markdown("#### Facts and event provenance")
    event_rows = [{"event_id": e.get("event_id"), "event": e.get("event"),
                   "received_at": e.get("received_at"), "occurred_at": e.get("occurred_at"),
                   "dialect": e.get("app_dialect"),
                   "properties": json.dumps(e.get("properties", {}), ensure_ascii=False)}
                  for e in state.get("events", [])]
    st.dataframe(pd.DataFrame(event_rows), width="stretch", hide_index=True)
    st.markdown("#### Decisions, checks, and evidence")
    for i in range(len(viewer_decisions) - 1, -1, -1):
        d = viewer_decisions[i]
        title = f"{d['decision_id']} · {d['action']} · {d['trigger'].get('deliver_at')}"
        with st.expander(title, expanded=(i == len(viewer_decisions) - 1)):
            st.write("**Goal**", d.get("goal") or "No measurable goal selected")
            st.write("**Why no action**", d.get("no_action_reason") or "Action published")
            st.write("**Dialect and conflicts**", d.get("dialect"))
            st.write("**Confidence**", d.get("confidence"))
            st.write("**Checks**", d.get("checks"))
            st.write("**Evidence**", d.get("evidence"))
            st.write("**Assumptions**", d.get("assumptions"))
            st.write("**Model trust boundary**", d.get("model"))
            st.write("**Decision time**", f"{d.get('decided_in_ms')} ms")
    st.markdown("#### Actions")
    st.json(viewer_actions)
    st.markdown("#### Outcome judgments and learning")
    st.json({"outcomes": viewer_outcomes, "learning": state.get("learning", [])})

with tab_impact:
    st.subheader("Randomized impact estimate")
    st.markdown(impact)
    st.caption("This estimate uses assigned arm (intent-to-treat). The served/unserved comparison is descriptive and selection-biased.")
    st.subheader("Outcome rows")
    if outcomes:
        st.dataframe(pd.DataFrame(outcomes), width="stretch", hide_index=True)

st.divider()
st.caption(f"Read-only data source: {ROOT}")
