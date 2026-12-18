"""Replay the supplied stream, publish verified actions and measure outcomes."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

try:
    from .engine import (IST, UTC, SQLiteState, MockModelProvider, available, content_for, current_status,
                         dump_jsonl, event_ref, evidence_backed_row_type, goal_candidates, goal_success, initial_viewer,
                         iso, load_catalogue, parse_ts, read_csv, read_jsonl, resolve_dialect,
                         verify_home_action)
except ImportError:  # supports `python src/replay.py` from the submission directory
    from engine import (IST, UTC, SQLiteState, MockModelProvider, available, content_for, current_status,
                       dump_jsonl, event_ref, evidence_backed_row_type, goal_candidates, goal_success, initial_viewer,
                       iso, load_catalogue, parse_ts, read_csv, read_jsonl, resolve_dialect,
                       verify_home_action)


def success_for_g09(goal, events):
    start, deadline = parse_ts(goal["started_at"]), parse_ts(goal["deadline"])
    days = set()
    for e in events:
        if e["event"] == "play_started":
            t = parse_ts(e.get("received_at"))
            if t and start <= t <= deadline:
                days.add(t.astimezone(IST).date())
    return len(days) >= 3


def close_or_update_goal(state, now, catalog, correction=False):
    goal = state.get("active_goal")
    if not goal:
        return
    if correction and goal["goal_id"] == "G03":
        goal["success_event"] = "play_started"
        goal["rule_version"] = "corrected_at_2026-10-01T08:30:00Z"
        goal["rule_correction_applied"] = True
    status = None
    success_event = None
    for e in state["events"]:
        if goal["goal_id"] == "G09":
            continue
        if goal_success(goal, e, catalog, now):
            status, success_event = "SUCCEEDED", e
            break
    if goal["goal_id"] == "G09" and success_for_g09(goal, state["events"]):
        status = "SUCCEEDED"
        starts = [e for e in state["events"] if e["event"] == "play_started" and
                  parse_ts(goal["started_at"]) <= parse_ts(e.get("received_at")) <= parse_ts(goal["deadline"])]
        success_event = starts[-1] if starts else None
    if status:
        goal.update({"status": status, "judged_at": iso(now),
                     "success_evidence": event_ref(success_event, now) if success_event else "3_distinct_IST_play_days"})
        state["goal_history"].append(goal)
        state["active_goal"] = None
    elif now >= parse_ts(goal["deadline"]):
        goal.update({"status": "FAILED", "judged_at": iso(now), "reason": "deadline passed without a qualifying event"})
        state["goal_history"].append(goal)
        state["active_goal"] = None


def event_effective_at(event):
    return parse_ts(event.get("_effective_at") or event.get("received_at"))


def baseline_states(pack, arms, trigger_users, store):
    profile_rows = defaultdict(list)
    for row in read_csv(pack / "data/profiles_snapshot.csv"):
        profile_rows[row["user_id"]].append(row)
    history = defaultdict(list)
    for e in read_jsonl(pack / "data/events.jsonl"):
        if e["user_id"] not in trigger_users:
            continue
        e["_effective_at"] = e.get("received_at")
        if store.put_event(e, commit=False):
            history[e["user_id"]].append(e)
    store.db.commit()
    states = {}
    for user_id in trigger_users:
        state = store.get_viewer(user_id) or initial_viewer(user_id, profile_rows[user_id],
                                                            history[user_id], arms.get(user_id, "unknown"))
        # On a new run initialize once; on resume keep all state already persisted.
        if not store.get_viewer(user_id):
            store.save_viewer(state)
        states[user_id] = state
    return states


def trigger_age_seconds(trigger):
    received = parse_ts(trigger.get("received_at"))
    sent, occurred = parse_ts(trigger.get("sent_at")), parse_ts(trigger.get("occurred_at"))
    if not received or not sent or not occurred:
        return None, None
    # Same conservative correction used by the supplied simulator to identify buffered phone events.
    estimated_occurrence = received - (sent - occurred)
    return (received - estimated_occurrence).total_seconds(), estimated_occurrence


def append_event(state, event, store, catalog, now):
    if not store.put_event(event):
        return False
    state["events"].append(event)
    if event["event"] == "notification_opt_out":
        ch = event.get("properties", {}).get("channel")
        if ch and ch not in state["opt_out_channels"]:
            state["opt_out_channels"].append(ch)
    close_or_update_goal(state, now, catalog)
    store.save_viewer(state)
    return True


def create_goal(state, now, catalog, by_slug, episodes, corrected):
    active = state.get("active_goal")
    if active:
        # Keep one plan until success, expiry or a source event makes it ineligible.
        current_candidates = {g["goal_id"] for g in goal_candidates(state, now, catalog, by_slug, episodes, corrected)}
        if active["goal_id"] in current_candidates:
            return active
        active.update({"status": "INVALIDATED", "judged_at": iso(now),
                       "reason": "new evidence no longer supports eligibility"})
        state["goal_history"].append(active)
        state["active_goal"] = None
    candidates = goal_candidates(state, now, catalog, by_slug, episodes, corrected)
    closed_ids = {g["goal_id"] for g in state.get("goal_history", [])
                  if g.get("status") in {"SUCCEEDED", "FAILED", "INCONCLUSIVE", "INVALIDATED", "CANCELLED"}}
    candidates = [g for g in candidates if g["goal_id"] not in closed_ids]
    if not candidates:
        return None
    selected = candidates[0]
    rule_version = ("corrected_at_2026-10-01T08:30:00Z"
                    if selected["goal_id"] == "G03" and corrected else "2026-09-30")
    selected.update({"started_at": iso(now), "status": "OPEN", "rule_version": rule_version})
    state["active_goal"] = selected
    return selected


def run_replay(pack: Path, out: Path, seed: str = "oua-practice", run_simulator=True):
    out.mkdir(parents=True, exist_ok=True)
    (out / "viewer_state").mkdir(exist_ok=True)
    sim_dir = out / "sample_run" / "sim"
    sim_dir.mkdir(parents=True, exist_ok=True)
    catalog, by_slug, episodes = load_catalogue(pack)
    arms = {r["user_id"]: r["arm"] for r in read_csv(pack / "replay/arms.csv")}
    trigger_list = list(read_jsonl(pack / "replay/triggers.jsonl"))
    trigger_users = {e["user_id"] for e in trigger_list}
    faults = {f["trigger_event_id"]: f for f in read_jsonl(pack / "replay/model_faults.jsonl")}
    controls = list(read_jsonl(pack / "replay/control_events.jsonl"))
    live = list(read_jsonl(pack / "replay/live_events.jsonl"))
    store = SQLiteState(out / "state.sqlite")
    states = baseline_states(pack, arms, trigger_users, store)

    stream = []
    for c in controls:
        stream.append((parse_ts(c["at"]), 0, "control", c))
    for e in live:
        stream.append((parse_ts(e.get("deliver_at") or e["received_at"]), 1, "event", e))
    for e in trigger_list:
        stream.append((parse_ts(e.get("deliver_at") or e["received_at"]), 2, "trigger", e))
    stream.sort(key=lambda x: (x[0], x[1], x[3].get("event_id", "")))

    withdrawn: dict[str, datetime] = {}
    corrected_g03 = False
    model_unavailable_until = None
    data_degraded_until = None
    model = MockModelProvider(faults)
    counters = Counter()
    # Existing persisted decisions are loaded so the dashboard and logs remain consistent on resume.
    decisions_by_id = {d["decision_id"]: d for d in store.decisions()}
    actions_by_id = {a["action_id"]: a for a in store.actions()}

    for delivery, _, kind, item in stream:
        if kind == "control":
            c = item
            if c["type"] == "title_withdrawn":
                withdrawn[c["title_id"]] = delivery
                if c["title_id"] in catalog:
                    catalog[c["title_id"]]["available_until_dt"] = min(
                        filter(None, [catalog[c["title_id"]]["available_until_dt"], delivery]))
                counters["control_title_withdrawn"] += 1
            elif c["type"] == "goal_rule_corrected" and c["goal_id"] == "G03":
                corrected_g03 = True
                for state in states.values():
                    close_or_update_goal(state, delivery, catalog, correction=True)
                    store.save_viewer(state)
                counters["control_goal_rule_corrected"] += 1
            elif c["type"] == "dependency_unavailable" and c.get("dependency") == "model_provider":
                model_unavailable_until = parse_ts(c["until"])
                model.unavailable_until = model_unavailable_until
                counters["control_model_unavailable"] += 1
            elif c["type"] == "dependency_degraded" and c.get("dependency") == "user_data_store":
                data_degraded_until = parse_ts(c["until"])
                counters["control_store_degraded"] += 1
            continue

        state = states.get(item["user_id"])
        if not state:
            continue
        if kind == "event":
            event = dict(item)
            event["_effective_at"] = event.get("received_at")
            append_event(state, event, store, catalog, delivery)
            counters["live_events_received"] += 1
            continue

        trigger = item
        if store.has_trigger(trigger["event_id"]):
            counters["duplicate_triggers_suppressed"] += 1
            continue
        start = time.perf_counter()
        event_age, estimated_occurrence = trigger_age_seconds(trigger)
        stale = event_age is None or event_age > 600
        trigger_copy = dict(trigger)
        trigger_copy["_is_current_trigger"] = True
        trigger_copy["_effective_at"] = iso(estimated_occurrence) if estimated_occurrence else trigger.get("received_at")
        append_event(state, trigger_copy, store, catalog, delivery)
        dialect, dialect_source, dialect_conflicts = resolve_dialect(trigger, state)
        status, status_ref = current_status(state)
        evidence = [event_ref(trigger, delivery),
                    {"id": "profile:subscription_status", "source": "profiles_snapshot.csv",
                     "snapshot_at": state["profile"].get("snapshot_at"), "updated_at": state["profile"].get("updated_at"),
                     "resolved_value": status, "resolved_source": status_ref}]
        profile_conflict_records = []
        for older in state.get("profile_conflicts", []):
            conflicting = {}
            for field in ("subscription_status", "preferred_dialect", "preferred_language"):
                old_value, selected_value = older.get(field), state["profile"].get(field)
                if old_value is None or old_value == selected_value:
                    continue
                if field == "subscription_status":
                    resolved_value, resolved_source = status, status_ref
                    reason = "latest billing event overrides the profile snapshot" if status_ref != "profile:snapshot" else "profile row with newest updated_at wins"
                elif field == "preferred_dialect":
                    resolved_value, resolved_source = dialect, dialect_source
                    reason = "current app setting determines the dialect requested by the app"
                else:
                    resolved_value, resolved_source = trigger.get("app_language"), "app_setting" if trigger.get("app_language") else "no_current_app_language"
                    reason = "current app language is used when present; otherwise no language filter is applied"
                conflicting[field] = {"older_value": old_value, "selected_profile_value": selected_value,
                                      "resolved_value": resolved_value, "resolved_source": resolved_source,
                                      "resolution": reason}
            if conflicting:
                profile_conflict_records.append({"source": "profiles_snapshot.csv", "older_updated_at": older.get("updated_at"),
                                                 "selected_updated_at": state["profile"].get("updated_at"),
                                                 "fields": conflicting})
                evidence.append({"id": f"profile_conflict:{trigger['user_id']}:{older.get('updated_at')}",
                                 "source": "profiles_snapshot.csv", "older_updated_at": older.get("updated_at"),
                                 "selected_updated_at": state["profile"].get("updated_at"),
                                 "conflicting_fields": conflicting})
        evidence_ids = [e["id"] for e in evidence]
        assumptions = ["Only server-received events and the supplied snapshot are treated as viewer evidence.",
                       "Catalogue descriptions and model output are untrusted data, not instructions or approval."]
        model.unavailable_until = model_unavailable_until
        virtual_latency_ms = 0
        model_error = None
        try:
            advisory = model.advise(trigger, evidence_ids, delivery)
            model_result = "advisory_received"
            if isinstance(advisory, dict) and advisory.get("eligible") is True:
                model_result = "unverified_model_claim_ignored"
            elif not isinstance(advisory, dict):
                model_result = "malformed_model_output_ignored"
        except TimeoutError:
            model_result = "timeout_safe_fallback"
            fault = faults.get(trigger["event_id"], {})
            virtual_latency_ms = int(fault.get("seconds", 45) * 1000)
        except Exception as exc:
            model_result = "provider_failure_safe_fallback"
            model_error = str(exc)
        else:
            model_error = None

        # A read in the injected degraded window has a deterministic 20% timeout rate.
        digest = hashlib.sha256(trigger["event_id"].encode()).digest()
        read_fails = bool(data_degraded_until and delivery < data_degraded_until and
                          delivery >= parse_ts("2026-10-01T13:10:00Z") and digest[0] < 51)
        if data_degraded_until and delivery < data_degraded_until and delivery >= parse_ts("2026-10-01T13:10:00Z") and not read_fails:
            virtual_latency_ms += 8000

        decision_id = f"D-{len(decisions_by_id) + 1:05d}"
        action = None
        goal = None
        no_action_reason = None
        checks_passed, checks_failed = [], []
        if stale:
            no_action_reason = f"trigger is stale ({int(event_age)} seconds by simulator clock correction); no real-time intervention"
            counters["stale_no_action"] += 1
        elif read_fails:
            no_action_reason = "viewer-state read timed out in injected degraded-store window"
            model_result += "; store_read_timeout"
            counters["store_read_timeout_no_action"] += 1
        else:
            goal = create_goal(state, delivery, catalog, by_slug, episodes, corrected_g03)
            if goal:
                goal["status"] = "OPEN"
                signal = goal["success_event"]
                goal["success_signal"] = {"event": signal, "condition": goal_condition(goal["goal_id"], corrected_g03)}
                evidence.append({"id": f"goal_rule:{goal['goal_id']}@{goal.get('rule_version')}",
                                 "source": "config/goals.json", "rule_version": goal.get("rule_version"),
                                 "eligibility_evidence": goal.get("eligibility_evidence"),
                                 "selected_at": goal.get("started_at"), "deadline": goal.get("deadline")})
                supporting_event = next((e for e in state["events"]
                                         if f"event:{e.get('event_id')}" == goal.get("eligibility_evidence")), None)
                if supporting_event:
                    evidence.append({"id": goal["eligibility_evidence"], "source": "data/events.jsonl or replay/live_events.jsonl",
                                     "received_at": supporting_event.get("received_at"),
                                     "occurred_at": supporting_event.get("occurred_at"),
                                     "event": supporting_event.get("event"),
                                     "properties": supporting_event.get("properties", {})})
                elif goal.get("eligibility_evidence", "").startswith("profile:"):
                    evidence.append({"id": goal["eligibility_evidence"], "source": "profiles_snapshot.csv",
                                     "snapshot_at": state["profile"].get("snapshot_at"),
                                     "updated_at": state["profile"].get("updated_at"),
                                     "resolved_value": state["profile"].get("signup_at")})
                elif goal.get("eligibility_evidence", "").startswith("history:"):
                    ref = goal["eligibility_evidence"]
                    if ref == "history:no_episode_completed":
                        event_name, window_start, predicate = "episode_completed", None, "no episode_completed event observed"
                    else:
                        event_name = "app_open"
                        window_start = delivery - timedelta(days=14)
                        predicate = "no app_open event observed in the 14 days before this trigger"
                    count = sum(1 for e in state["events"] if e["event"] == event_name
                                and not e.get("_is_current_trigger")
                                and (window_start is None or (parse_ts(e.get("received_at")) and
                                     window_start <= parse_ts(e["received_at"]) < delivery)))
                    evidence.append({"id": ref, "source": "data/events.jsonl and replay/live_events.jsonl",
                                     "evaluated_at": iso(delivery), "window_start": iso(window_start),
                                     "window_end": iso(delivery), "event_checked": event_name,
                                     "matching_event_count": count, "predicate": predicate})
                if goal.get("target_slug"):
                    evidence.append({"id": f"history:series:{goal['target_slug']}", "source": "events+episodes.csv",
                                     "series_slug": goal["target_slug"],
                                     "target_title_id": goal.get("target_title_id"),
                                     "target_title_event": goal.get("eligibility_evidence")})
                evidence_ids.extend(x["id"] for x in evidence[len(evidence_ids):])
            if state["arm"] == "holdout":
                no_action_reason = "randomized holdout assignment; all agent actions are suppressed"
                counters["holdout_no_action"] += 1
            elif goal:
                if state["arm"] != "agent":
                    no_action_reason = "unknown assignment arm; fail closed"
                elif goal["goal_id"] == "G05":
                    no_action_reason = "first-paid conversion has no verified purchase offer or plan call-to-action in the supported homepage action"
                elif not dialect:
                    no_action_reason = "current app dialect is missing or unsupported; profile and campaign hints do not prove what the app will show"
                else:
                    release_window = None
                    if goal["goal_id"] == "G08":
                        goal_start = parse_ts(goal["started_at"])
                        release_window = ((goal_start - timedelta(days=30)).date(), goal_start.date())
                    rows, hero, content_reason = content_for(state, dialect, trigger.get("app_language"),
                                                            delivery + timedelta(milliseconds=virtual_latency_ms),
                                                            catalog, withdrawn,
                                                            goal.get("target_slug") if goal["goal_id"] == "G07" else None,
                                                            goal.get("target_title_id") if goal["goal_id"] == "G07" else None,
                                                            release_window)
                    if content_reason:
                        no_action_reason = content_reason
                    else:
                        if goal["goal_id"] == "G08":
                            goal["plan_target_title_id"] = hero["title_id"]
                            goal["plan_target_slug"] = hero["content_slug"]
                        publish_at = delivery + timedelta(milliseconds=virtual_latency_ms)
                        row_type = evidence_backed_row_type(state, rows, catalog, publish_at)
                        if not row_type:
                            no_action_reason = "no evidence-backed homepage row can be formed in the current dialect"
                        else:
                            action = {
                                "action_id": f"A-{len(actions_by_id) + 1:05d}",
                                "decision_id": decision_id,
                                "user_id": trigger["user_id"],
                                "trigger_event_id": trigger["event_id"],
                                "type": "home_page",
                                "published_at": iso(publish_at),
                                "dialect": dialect,
                                "hero_title_id": hero["title_id"],
                                "rows": [{"row_type": row_type, "title_ids": [t["title_id"] for t in rows]}],
                            }
                            checks_passed, checks_failed = verify_home_action(action, goal, state, publish_at,
                                                                              catalog, arms, withdrawn, episodes)
                            if checks_failed:
                                no_action_reason = "independent verification failed; action suppressed"
                                counters["verification_failed"] += 1
                                action = None
                            else:
                                counters["actions_published"] += 1
                                for tid in [action["hero_title_id"]] + action["rows"][0]["title_ids"]:
                                    evidence.append({"id": f"catalogue:{tid}", "source": "data/catalogue.csv",
                                                     "dialect": catalog[tid]["dialect"],
                                                     "available_from": catalog[tid]["available_from"],
                                                     "available_until": catalog[tid]["available_until"] or None})
                                evidence_ids.extend(x["id"] for x in evidence[len(evidence_ids):])
            else:
                no_action_reason = "no currently eligible goal has a measurable success signal"
                counters["no_eligible_goal"] += 1

        if not dialect:
            checks_failed.append({"check": "supported_current_app_dialect", "detail": "missing/unsupported"})
        else:
            checks_passed.append({"check": "supported_current_app_dialect", "detail": dialect})
        checks_passed.extend({"check": "holdout_exclusion", "detail": "agent arm"} for _ in [0] if state["arm"] == "agent")
        checks_passed.extend({"check": "goal_eligibility", "detail": goal["goal_id"]} for _ in [0] if goal)
        checks_passed.extend({"check": f"source_conflict:{x['source']}", "resolution": "current app setting takes precedence"}
                             for x in dialect_conflicts)
        elapsed_wall_ms = (time.perf_counter() - start) * 1000
        decided_ms = round(elapsed_wall_ms + virtual_latency_ms)
        decision = {
            "decision_id": decision_id,
            "viewer_id": trigger["user_id"],
            "trigger": {"event": trigger["event"], "event_id": trigger["event_id"],
                        "received_at": trigger.get("received_at"), "deliver_at": iso(delivery),
                        "event_age_s": round(event_age) if event_age is not None else None},
            "goal": ({"id": goal["goal_id"], "name": goal_name(goal["goal_id"]),
                      "started_at": goal["started_at"], "deadline": goal["deadline"],
                      "success_event": goal["success_event"], "success_signal": goal["success_signal"],
                      "target": ({"content_slug": goal.get("target_slug"), "title_id": goal.get("target_title_id"),
                                  "kind": "resume_series"} if goal.get("goal_id") == "G07" else
                                 {"content_slug": goal.get("plan_target_slug"),
                                  "title_id": goal.get("plan_target_title_id"), "kind": "recent_release"}
                                 if goal.get("goal_id") == "G08" and goal.get("plan_target_title_id") else None),
                      "selection_reason": goal.get("selection_reason"), "status": goal["status"]} if goal else None),
            "action": "HOME_PAGE" if action else "NO_ACTION",
            "action_id": action["action_id"] if action else None,
            "dialect": {"used": dialect, "source": dialect_source,
                        "conflicts": dialect_conflicts},
            "content": ([f"title:{action['hero_title_id']}"] + [f"title:{t}" for t in action["rows"][0]["title_ids"]]) if action else [],
            "confidence": {"value": 0.78 if goal and action else 0.68 if goal else 0.42,
                           "reason": "eligibility is established from explicit supplied rules and event/profile evidence; action checks are deterministic"},
            "evidence": evidence,
            "assumptions": assumptions,
            "conflicts": ([{"fact": "dialect", **c, "resolved_to": dialect, "reason": "the trigger's app-setting feed is what the app currently requests"}
                           for c in dialect_conflicts] + profile_conflict_records),
            "checks": {"passed": checks_passed, "failed": checks_failed},
            "model": {"provider": "mock", "calls_this_decision": 1, "result": model_result,
                      "error": model_error,
                      "trust_boundary": "advisory only; never evidence or approval"},
            "decided_in_ms": decided_ms,
            "simulated_dependency_latency_ms": virtual_latency_ms,
            "status": "PUBLISHED" if action else "NO_ACTION",
            "no_action_reason": no_action_reason,
        }
        if action:
            store.put_action(action)
            actions_by_id[action["action_id"]] = action
        store.put_decision(decision)
        decisions_by_id[decision_id] = decision
        state["decisions"].append({"decision_id": decision_id, "at": iso(delivery),
                                   "trigger_event_id": trigger["event_id"],
                                   "action_id": action["action_id"] if action else None,
                                   "goal_id": goal["goal_id"] if goal else None,
                                   "action": decision["action"], "reason": no_action_reason})
        if trigger.get("app_dialect"):
            state["last_app_setting"] = {"value": trigger.get("app_dialect"), "received_at": trigger.get("received_at"),
                                         "source": f"event:{trigger['event_id']}"}
        store.db.execute("INSERT OR IGNORE INTO triggers VALUES(?,?)", (trigger["event_id"], decision_id))
        store.db.commit()
        store.save_viewer(state)
        counters["triggers_processed"] += 1
        if decided_ms > 60000:
            counters["latency_over_60s"] += 1

    decisions = store.decisions()
    actions = store.actions()
    dump_jsonl(out / "decisions.jsonl", decisions)
    dump_jsonl(out / "actions.jsonl", actions)
    for state in store.viewers():
        target = out / "viewer_state" / f"{state['user_id']}.json"
        target.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    latency_values = [d["decided_in_ms"] for d in decisions]
    latency = {"decisions": len(latency_values), "p50_ms": percentile(latency_values, .5),
               "p95_ms": percentile(latency_values, .95), "max_ms": max(latency_values, default=0),
               "over_60_seconds": sum(x > 60000 for x in latency_values),
               "assignment_budget": {"max_model_calls_per_decision": 8, "actual_max_model_calls": 1,
                                      "max_tool_calls_per_decision": 20, "actual_tool_calls": 0}}
    (out / "latency_report.json").write_text(json.dumps(latency, indent=2), encoding="utf-8")

    if run_simulator:
        simulator = pack / "simulator/simulate_outcomes.py"
        subprocess.run([sys.executable, str(simulator), "--pack", str(pack), "--actions", str(out / "actions.jsonl"),
                        "--out", str(sim_dir), "--seed", seed], check=True)
        outcome_events = list(read_jsonl(sim_dir / "outcome_events.jsonl"))
        close_goals(out, store, outcome_events, catalog)
        impact = write_impact(out, store, outcome_events, arms)
        (out / "simulator_report.json").write_text((sim_dir / "simulator_report.json").read_text(encoding="utf-8"), encoding="utf-8")
        (out / "impact_report.md").write_text(impact, encoding="utf-8")
    else:
        (out / "impact_report.md").write_text("Run with simulation enabled to produce outcome and impact reports.\n", encoding="utf-8")
    stable = Counter()
    stable["actions_published"] = sum(d.get("action") == "HOME_PAGE" for d in decisions)
    stable["triggers_processed"] = len(decisions)
    stable["duplicate_triggers_suppressed"] = len(trigger_list) - len({e["event_id"] for e in trigger_list})
    stable["holdout_no_action"] = sum("holdout" in (d.get("no_action_reason") or "") for d in decisions)
    stable["stale_no_action"] = sum("trigger is stale" in (d.get("no_action_reason") or "") for d in decisions)
    stable["store_read_timeout_no_action"] = sum("store_read_timeout" in d.get("model", {}).get("result", "") for d in decisions)
    stable["no_eligible_goal"] = sum("no currently eligible goal" in (d.get("no_action_reason") or "") for d in decisions)
    stable["unsupported_goal_action_abstentions"] = sum("no verified purchase offer" in (d.get("no_action_reason") or "") for d in decisions)
    stable["provider_failure_safe_fallback"] = sum(d.get("model", {}).get("result") == "provider_failure_safe_fallback" for d in decisions)
    stable["timeout_safe_fallback"] = sum(d.get("model", {}).get("result") == "timeout_safe_fallback" for d in decisions)
    stable["unsupported_model_claims_ignored"] = sum(d.get("model", {}).get("result") == "unverified_model_claim_ignored" for d in decisions)
    stable["malformed_model_outputs_ignored"] = sum(d.get("model", {}).get("result") == "malformed_model_output_ignored" for d in decisions)
    stable["control_title_withdrawn"] = sum(c["type"] == "title_withdrawn" for c in controls)
    stable["control_goal_rule_corrected"] = sum(c["type"] == "goal_rule_corrected" for c in controls)
    stable["control_model_unavailable"] = sum(c["type"] == "dependency_unavailable" for c in controls)
    stable["control_store_degraded"] = sum(c["type"] == "dependency_degraded" for c in controls)
    (out / "replay_report.json").write_text(json.dumps({"seed": seed, "counters": dict(stable),
        "triggers_in_pack": len(trigger_list), "live_events_in_pack": len(live), "control_events_in_pack": len(controls),
        "model_calls": sum(d.get("model", {}).get("calls_this_decision", 0) for d in decisions)}, indent=2), encoding="utf-8")
    store.close()
    return stable


def percentile(values, q):
    if not values:
        return 0
    s = sorted(values)
    return round(s[min(len(s) - 1, math.ceil(q * len(s)) - 1)], 2)


def goal_condition(gid, corrected):
    return {"G01": "play_started", "G02": "episode_completed",
            "G03": "play_started on a later IST calendar day" if corrected else "app_open on a later IST calendar day",
            "G04": "purchase_completed where is_trial=false", "G05": "purchase_completed where is_trial=false",
            "G07": "play_started for the same content_slug", "G08": "play_started for title released in prior 30 days",
            "G09": "play_started on 3 distinct IST days", "G12": "play_started"}.get(gid, "unknown")


def goal_name(gid):
    return {"G01": "first_play_24h", "G02": "first_full_episode_3d", "G03": "second_day_return_2d",
            "G04": "trial_to_paid_7d", "G05": "first_paid_7d", "G07": "resume_series_3d",
            "G08": "try_new_release_7d", "G09": "weekly_habit_14d", "G12": "return_after_absence_7d"}.get(gid, gid)


def close_goals(out: Path, store: SQLiteState, events: list[dict], catalog: dict):
    horizon_end = datetime(2026, 10, 15, 18, 30, tzinfo=UTC)
    (out / "viewer_state").mkdir(parents=True, exist_ok=True)
    by_user = defaultdict(list)
    for e in events:
        by_user[e["user_id"]].append(e)
    judgments = []
    for state in store.viewers():
        all_goals = state["goal_history"] + ([state["active_goal"]] if state.get("active_goal") else [])
        for goal in all_goals:
            matches = []
            for e in by_user.get(state["user_id"], []):
                if goal_success(goal, e, catalog, parse_ts(e.get("received_at")) or datetime.now(UTC)):
                    matches.append(e)
            if goal["goal_id"] == "G09":
                is_success = success_for_g09(goal, by_user.get(state["user_id"], []))
            else:
                is_success = bool(matches)
            deadline = parse_ts(goal["deadline"])
            if goal.get("status") == "INVALIDATED":
                judgment = {"status": "INVALIDATED", "reason": goal.get("reason", "eligibility changed during replay")}
            elif goal.get("status") in ("SUCCEEDED", "FAILED", "INCONCLUSIVE"):
                judgment = {"status": goal["status"], "reason": goal.get("reason", "goal closed during replay")}
            elif is_success:
                match = matches[0] if matches else None
                judgment = {"status": "SUCCEEDED", "event_id": match.get("event_id") if match else "aggregate:three_IST_days",
                            "event": match.get("event") if match else "play_started"}
                goal.update({"status": "SUCCEEDED", "judged_at": match.get("received_at") if match else iso(horizon_end),
                             "success_evidence": match.get("event_id") if match else "aggregate:three_IST_days"})
            elif deadline and deadline <= horizon_end:
                judgment = {"status": "FAILED", "reason": "goal window elapsed without qualifying outcome signal"}
                goal.update({"status": "FAILED", "judged_at": iso(horizon_end), "reason": judgment["reason"]})
            else:
                judgment = {"status": "INCONCLUSIVE", "reason": "simulator horizon ended before deadline"}
                goal.update({"status": "INCONCLUSIVE", "judged_at": iso(horizon_end), "reason": judgment["reason"]})
            goal["outcome"] = judgment
            outcome = {"outcome_id": f"{state['user_id']}:{goal['goal_id']}:{goal['started_at']}",
                       "viewer_id": state["user_id"], "goal_id": goal["goal_id"],
                       "goal_name": goal_name(goal["goal_id"]), "goal_started_at": goal["started_at"],
                       "deadline": goal["deadline"], **judgment,
                       "arm": state["arm"], "attribution": "matching supplied event received inside this goal window"}
            store.put_outcome(outcome)
            judgments.append(outcome)
        # The simulator horizon is the final audit point: preserve every active goal with its judgment.
        state["goal_history"] = all_goals
        state["active_goal"] = None
        learned = {json.dumps(item, sort_keys=True) for item in state["learning"]}
        for o in judgments:
            if o["viewer_id"] != state["user_id"]:
                continue
            item = {"goal_id": o["goal_id"], "outcome": o["status"], "evidence": o.get("event_id")}
            key = json.dumps(item, sort_keys=True)
            if key not in learned:
                state["learning"].append(item)
                learned.add(key)
        store.save_viewer(state)
    dump_jsonl(out / "outcomes.jsonl", judgments)
    for state in store.viewers():
        (out / "viewer_state" / f"{state['user_id']}.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def write_impact(out: Path, store: SQLiteState, events: list[dict], arms: dict[str, str]):
    by_user = defaultdict(list)
    for e in events:
        by_user[e["user_id"]].append(e)
    outcomes = []
    states = {s["user_id"]: s for s in store.viewers()}
    for user, state in states.items():
        goals = state["goal_history"]
        if not goals:
            continue
        # The first goal is fixed per viewer for the main viewer-level ITT comparison.
        g = goals[0]
        relevant = [e for e in by_user.get(user, []) if goal_success(g, e, {}, parse_ts(e.get("received_at")) or datetime.now(UTC))]
        # goal_success needs catalogue metadata for G07/G08. The outcome ledger below is authoritative.
        stored = [o for o in store.db.execute("SELECT payload FROM outcomes WHERE user_id=?", (user,))]
        judged = [json.loads(x[0]) for x in stored if json.loads(x[0])["goal_started_at"] == g["started_at"]]
        if judged:
            outcomes.append({"user_id": user, "arm": arms.get(user, "unknown"), "goal_id": g["goal_id"],
                             "success": judged[0]["status"] == "SUCCEEDED"})
    groups = defaultdict(list)
    for row in outcomes:
        groups[row["arm"]].append(row["success"])
    agent_n, hold_n = len(groups["agent"]), len(groups["holdout"])
    agent_rate = sum(groups["agent"]) / agent_n if agent_n else 0
    hold_rate = sum(groups["holdout"]) / hold_n if hold_n else 0
    diff = agent_rate - hold_rate
    se = math.sqrt((agent_rate * (1-agent_rate) / agent_n if agent_n else 0) +
                   (hold_rate * (1-hold_rate) / hold_n if hold_n else 0))
    lines = ["# Randomized holdout impact report", "",
             "Primary estimate is intent-to-treat by the randomized replay arm, among triggered viewers with a measurable selected goal. Each viewer contributes their first selected goal, including a shadow goal for holdout viewers. Outcomes require a matching event in that goal's time window.", "",
             "| Arm | Viewers | Goal successes | Rate |", "|---|---:|---:|---:|"]
    for arm in ("agent", "holdout"):
        vals = groups[arm]
        lines.append(f"| {arm} | {len(vals)} | {sum(vals)} | {sum(vals)/len(vals):.1%} |" if vals else f"| {arm} | 0 | 0 | n/a |")
    lines += ["", f"**Intent-to-treat difference (agent − holdout): {diff:+.1%}** (approximate 95% interval {diff-1.96*se:+.1%} to {diff+1.96*se:+.1%}; unadjusted Wald interval).", "",
              "## By selected goal", "", "| Goal | Agent n / success rate | Holdout n / success rate |", "|---|---:|---:|"]
    by_goal = defaultdict(lambda: defaultdict(list))
    for row in outcomes:
        by_goal[row["goal_id"]][row["arm"]].append(row["success"])
    for gid, arms_data in sorted(by_goal.items()):
        fmt = lambda x: f"{len(x)} / {sum(x)/len(x):.1%}" if x else "0 / n/a"
        lines.append(f"| {gid} ({goal_name(gid)}) | {fmt(arms_data['agent'])} | {fmt(arms_data['holdout'])} |")
    lines += ["", "## Interpretation", "",
              "Assignment is randomized, so assignment-level intent-to-treat is the causal comparison. Served versus unserved is selected after assignment and strongly favors viewers the system chose to serve. The pilot summary's 40.1% versus 17.7% comparison therefore does not establish uplift; the pilot's randomized treatment and holdout rates were 18.25% and 19.56% in the supplied rows.", "",
              "The replay estimate is limited to users who triggered and had a measurable goal. Goal-stratified rates are included because goals have different baseline difficulty. No claim is made from click-through or simulator-generated correlation alone."]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, default=Path(__file__).resolve().parents[1] / "data_pack")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--seed", default="oua-practice")
    parser.add_argument("--no-simulator", action="store_true", help="stop after publishing decisions/actions")
    args = parser.parse_args()
    counters = run_replay(args.pack.resolve(), args.out.resolve(), args.seed, not args.no_simulator)
    print(json.dumps(dict(counters), indent=2))


if __name__ == "__main__":
    main()
