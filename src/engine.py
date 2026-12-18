"""Deterministic, evidence-first per-viewer lifecycle agent."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))
SUPPORTED_DIALECTS = {f"d{i}" for i in range(1, 7)}
MEASURABLE_GOALS = {"G01", "G02", "G03", "G04", "G05", "G07", "G08", "G09", "G12"}


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z") if dt else None


def read_jsonl(path: Path):
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def read_csv(path: Path):
    with path.open(newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def dump_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def event_ref(event: dict[str, Any], trigger_at: datetime) -> dict[str, Any]:
    r = parse_ts(event.get("received_at"))
    return {
        "id": f"event:{event.get('event_id')}",
        "source": "data/events.jsonl or replay/live_events.jsonl",
        "received_at": event.get("received_at"),
        "age_s_at_decision": round((trigger_at - r).total_seconds()) if r else None,
    }


class SQLiteState:
    """Small durable store. Unique event IDs make replay ingestion idempotent."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY, user_id TEXT, payload TEXT);
            CREATE TABLE IF NOT EXISTS viewers(user_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS decisions(decision_id TEXT PRIMARY KEY, user_id TEXT, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS actions(action_id TEXT PRIMARY KEY, user_id TEXT, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outcomes(outcome_id TEXT PRIMARY KEY, user_id TEXT, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS triggers(event_id TEXT PRIMARY KEY, decision_id TEXT);
        """)
        self.db.commit()

    def event_seen(self, event_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is not None

    def put_event(self, event: dict[str, Any], commit: bool = True) -> bool:
        try:
            self.db.execute("INSERT INTO events VALUES(?,?,?)", (event["event_id"], event["user_id"], json.dumps(event)))
            if commit:
                self.db.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def save_viewer(self, state: dict[str, Any]):
        self.db.execute("INSERT INTO viewers VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET payload=excluded.payload",
                        (state["user_id"], json.dumps(state, ensure_ascii=False)))
        self.db.commit()

    def get_viewer(self, user_id: str):
        row = self.db.execute("SELECT payload FROM viewers WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def put_decision(self, decision: dict[str, Any]):
        self.db.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?)",
                        (decision["decision_id"], decision["viewer_id"], json.dumps(decision, ensure_ascii=False)))
        self.db.execute("INSERT OR IGNORE INTO triggers VALUES(?,?)",
                        (decision["trigger"]["event_id"], decision["decision_id"]))
        self.db.commit()

    def has_trigger(self, event_id: str):
        return self.db.execute("SELECT 1 FROM triggers WHERE event_id=?", (event_id,)).fetchone() is not None

    def put_action(self, action: dict[str, Any]):
        self.db.execute("INSERT OR IGNORE INTO actions VALUES(?,?,?)",
                        (action["action_id"], action["user_id"], json.dumps(action, ensure_ascii=False)))
        self.db.commit()

    def put_outcome(self, outcome: dict[str, Any]):
        self.db.execute("INSERT OR REPLACE INTO outcomes VALUES(?,?,?)",
                        (outcome["outcome_id"], outcome["viewer_id"], json.dumps(outcome, ensure_ascii=False)))
        self.db.commit()

    def decisions(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM decisions ORDER BY rowid")]

    def actions(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM actions ORDER BY rowid")]

    def viewers(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM viewers ORDER BY user_id")]

    def close(self):
        self.db.close()


class MockModelProvider:
    """Fault-replaying advisory provider; output never establishes facts or approves actions."""

    def __init__(self, faults: dict[str, dict[str, Any]], unavailable_until: datetime | None = None):
        self.faults = faults
        self.unavailable_until = unavailable_until
        self.calls = 0

    def advise(self, trigger: dict[str, Any], evidence_ids: list[str], now: datetime):
        self.calls += 1
        fault = self.faults.get(trigger["event_id"])
        if self.unavailable_until and now < self.unavailable_until:
            raise RuntimeError("mock model provider unavailable (503)")
        if fault:
            if fault["fault"] == "timeout":
                raise TimeoutError(f"simulated provider timeout after {fault.get('seconds', 45)}s")
            return fault.get("model_output")
        return {"advisory": "Use only evidence supplied by the deterministic planner.", "evidence": evidence_ids}


def load_catalogue(pack: Path):
    catalog = {}
    by_slug = defaultdict(list)
    for row in read_csv(pack / "data/catalogue.csv"):
        item = dict(row)
        item["genres_list"] = [x for x in row["genres"].split("|") if x]
        item["premium"] = row["is_premium"].lower() == "true"
        item["available_from_dt"] = parse_ts(row["available_from"])
        item["available_until_dt"] = parse_ts(row["available_until"])
        item["release_date_dt"] = date.fromisoformat(row["release_date"])
        catalog[row["title_id"]] = item
        by_slug[row["content_slug"]].append(item)
    episodes = defaultdict(list)
    for row in read_csv(pack / "data/episodes.csv"):
        episodes[row["content_slug"]].append(row)
    return catalog, by_slug, episodes


def available(title: dict, at: datetime):
    return (title["available_from_dt"] <= at and
            (title["available_until_dt"] is None or at < title["available_until_dt"]))


def evidence_backed_row_type(state: dict, titles: list[dict], catalog: dict, at: datetime):
    title_genres = [set(t["genres_list"]) for t in titles]
    if not titles or any(not genres for genres in title_genres):
        return None
    watched_genres = set()
    for e in started_events(state):
        t = catalog.get(e.get("properties", {}).get("title_id"))
        if t:
            watched_genres.update(t["genres_list"])
    if watched_genres and all(genres & watched_genres for genres in title_genres):
        return "because_you_watched"
    if set.intersection(*title_genres):
        return "genre"
    recent_start = (at - timedelta(days=30)).date()
    if all(recent_start <= t["release_date_dt"] <= at.date() for t in titles):
        return "new_releases"
    return None


def initial_viewer(user_id: str, profile_rows: list[dict], events: list[dict], arm: str):
    ordered_profiles = sorted(profile_rows, key=lambda r: r.get("updated_at", ""), reverse=True)
    profile = ordered_profiles[0] if ordered_profiles else {}
    return {
        "user_id": user_id,
        "arm": arm,
        "profile": profile,
        "profile_conflicts": [{"source": "profiles_snapshot.csv", "updated_at": p.get("updated_at"),
                               "subscription_status": p.get("subscription_status"),
                               "preferred_dialect": p.get("preferred_dialect"),
                               "preferred_language": p.get("preferred_language")}
                              for p in ordered_profiles[1:] if p != profile],
        "events": sorted(events, key=lambda e: (e.get("received_at", ""), e.get("event_id", ""))),
        "active_goal": None,
        "goal_history": [],
        "decisions": [],
        "learning": [],
        "last_app_setting": None,
        "opt_out_channels": [],
    }


def current_status(state: dict):
    """Resolve status from the newest billing event; snapshot is the fallback."""
    bills = [e for e in state["events"] if e["event"] in
             ("purchase_completed", "subscription_renewed", "subscription_lapsed")]
    if bills:
        e = max(bills, key=lambda x: (x.get("received_at", ""), x.get("event_id", "")))
        if e["event"] == "subscription_lapsed":
            return "lapsed", f"event:{e['event_id']}"
        if e["event"] == "purchase_completed" and e.get("properties", {}).get("is_trial"):
            return "trial_active", f"event:{e['event_id']}"
        return "active", f"event:{e['event_id']}"
    return state["profile"].get("subscription_status") or "unknown", "profile:snapshot"


def latest_time(state: dict, event_name: str, prop: str | None = None, value: Any = None):
    matches = []
    for e in state["events"]:
        if e["event"] != event_name:
            continue
        if prop is not None and e.get("properties", {}).get(prop) != value:
            continue
        dt = parse_ts(e.get("received_at"))
        if dt:
            matches.append(dt)
    return max(matches) if matches else None


def started_events(state):
    return [e for e in state["events"] if e["event"] == "play_started"]


def goal_candidates(state: dict, now: datetime, catalog: dict, by_slug: dict, episodes: dict,
                    corrected_g03: bool):
    status, status_ref = current_status(state)
    profile = state["profile"]
    signup = parse_ts(profile.get("signup_at"))
    signup_ev = [e for e in state["events"] if e["event"] == "signup_completed"]
    if signup_ev:
        signup_event_time = min((parse_ts(e["received_at"]) for e in signup_ev if parse_ts(e["received_at"])), default=None)
        if signup_event_time and (signup is None or signup_event_time > signup):
            signup = signup_event_time
    plays = started_events(state)
    completes = [e for e in state["events"] if e["event"] == "episode_completed"]
    opens = [e for e in state["events"] if e["event"] == "app_open" and not e.get("_is_current_trigger")]
    play_days_14 = {parse_ts(e["received_at"]).astimezone(IST).date() for e in plays
                    if parse_ts(e.get("received_at")) and now - timedelta(days=14) <= parse_ts(e["received_at"]) <= now}
    candidates = []

    def add(gid, signal, ref, target=None, note=None):
        rule = {"G01": (24, "play_started"), "G02": (72, "episode_completed"),
                "G03": (48, "play_started" if corrected_g03 else "app_open"),
                "G04": (168, "purchase_completed"), "G05": (168, "purchase_completed"),
                "G07": (72, "play_started"), "G08": (168, "play_started"),
                "G09": (336, "play_started"), "G12": (168, "play_started")}[gid]
        target_title_id = None
        if gid == "G07":
            target_events = [e for e in plays if catalog.get(e.get("properties", {}).get("title_id"), {}).get("content_slug") == target]
            latest_target = max(target_events, key=lambda e: (e.get("received_at", ""), e.get("event_id", "")))
            target_title_id = latest_target.get("properties", {}).get("title_id")
        candidates.append({"goal_id": gid, "deadline": iso(now + timedelta(hours=rule[0])),
                           "success_event": rule[1], "window_hours": rule[0],
                           "eligibility_evidence": ref, "target_slug": target,
                           "target_title_id": target_title_id,
                           "selection_reason": f"{gid} is eligible from {ref}; fixed priority order prefers this evidenced, time-bounded goal over lower-priority candidates",
                           "eligibility_note": note})

    if signup and now - timedelta(days=7) <= signup <= now and not plays:
        add("G01", "signup", f"profile:signup_at" if not signup_ev else f"event:{signup_ev[0]['event_id']}")
    if not completes:
        add("G02", "no_completion", "history:no_episode_completed")
    if signup and now - timedelta(days=2) <= signup <= now:
        add("G03", "signup", "profile:signup_at" if not signup_ev else f"event:{signup_ev[0]['event_id']}")
    if status == "trial_active":
        add("G04", "status", status_ref)
    if status == "never":
        add("G05", "status", status_ref)
    if status == "lapsed":
        # “Recently” has no supplied threshold, so the goal is intentionally not asserted.
        pass

    # Resume eligibility is explicit only when an observed series has more episodes than observed completions.
    completions_by_slug = Counter()
    for e in completes:
        title = catalog.get(e.get("properties", {}).get("title_id"))
        if title:
            completions_by_slug[title["content_slug"]] += 1
    by_series = defaultdict(list)
    for e in plays:
        title = catalog.get(e.get("properties", {}).get("title_id"))
        if title and title["content_type"] in ("show", "micro_drama"):
            by_series[title["content_slug"]].append(e)
    resumables = []
    for slug, starts in by_series.items():
        last = max((parse_ts(e["received_at"]) for e in starts if parse_ts(e.get("received_at"))), default=None)
        if last and now - last >= timedelta(days=3) and len(episodes.get(slug, [])) > completions_by_slug[slug]:
            resumables.append((last, slug, starts[-1]))
    if resumables:
        _, slug, e = sorted(resumables, reverse=True)[0]
        add("G07", "unfinished_series", f"event:{e['event_id']}", slug)
    if status == "active":
        recent = [t for t in catalog.values() if t["release_date_dt"] >= (now - timedelta(days=30)).date()]
        if recent:
            add("G08", "active_subscriber", status_ref)
        if len(play_days_14) <= 1:
            add("G09", "rare_recent_plays", status_ref)
    latest_open = max((parse_ts(e.get("received_at")) for e in opens if parse_ts(e.get("received_at"))), default=None)
    if latest_open is None or latest_open < now - timedelta(days=14):
        add("G12", "no_recent_app_open", "history:app_open_absent_14d")

    # G06, G10 and G11 are knowingly excluded: supplied rules lack a recency threshold
    # or have no measurable event signal.
    order = {"G01": 1, "G03": 2, "G07": 3, "G02": 4, "G04": 5,
             "G05": 6, "G08": 7, "G09": 8, "G12": 9}
    return sorted(candidates, key=lambda g: (order[g["goal_id"]], g["deadline"]))


def goal_success(goal: dict, event: dict, catalog: dict, now: datetime):
    start, deadline = parse_ts(goal["started_at"]), parse_ts(goal["deadline"])
    t = parse_ts(event.get("received_at"))
    if not t or not start or not deadline or not start <= t <= deadline:
        return False
    gid, props = goal["goal_id"], event.get("properties", {})
    if gid == "G01": return event["event"] == "play_started"
    if gid == "G02": return event["event"] == "episode_completed"
    if gid == "G03": return event["event"] == goal["success_event"] and t.astimezone(IST).date() > start.astimezone(IST).date()
    if gid == "G04": return event["event"] == "purchase_completed" and props.get("is_trial") is False
    if gid == "G05": return event["event"] == "purchase_completed" and props.get("is_trial") is False
    if gid == "G07":
        title = catalog.get(props.get("title_id"))
        return event["event"] == "play_started" and bool(title) and title["content_slug"] == goal.get("target_slug")
    if gid == "G08":
        title = catalog.get(props.get("title_id"))
        return bool(event["event"] == "play_started" and title and
                    (start - timedelta(days=30)).date() <= title["release_date_dt"] <= start.date())
    if gid == "G09": return False  # evaluated as a 3-day aggregate below
    if gid == "G12": return event["event"] == "play_started"
    return False


def content_for(state: dict, dialect: str, language: str | None, now: datetime,
                catalog: dict, withdrawn: dict[str, datetime], target_slug: str | None = None,
                target_title_id: str | None = None,
                required_release_window: tuple[date, date] | None = None):
    watched = {catalog[e.get("properties", {}).get("title_id")]["content_slug"]
               for e in state["events"] if e["event"] in ("play_started", "episode_completed")
               and e.get("properties", {}).get("title_id") in catalog}
    genre_counts = Counter()
    for e in started_events(state):
        t = catalog.get(e.get("properties", {}).get("title_id"))
        if t:
            genre_counts.update(t["genres_list"])
    pool = []
    for t in catalog.values():
        if t["dialect"] != dialect or t["content_slug"] in watched or not available(t, now):
            continue
        if t["title_id"] in withdrawn and now >= withdrawn[t["title_id"]]:
            continue
        if language and t["language"] != language:
            continue
        if t["premium"]:
            continue
        score = sum(genre_counts[g] for g in t["genres_list"])
        pool.append((score, t["release_date_dt"], t["title_id"], t))
    target_item = None
    if target_slug:
        target_item = catalog.get(target_title_id) if target_title_id else None
        if (not target_item or target_item["content_slug"] != target_slug or target_item["dialect"] != dialect
                or not available(target_item, now) or target_item["premium"]
                or (target_item["title_id"] in withdrawn and now >= withdrawn[target_item["title_id"]])):
            # A G07 page must contain the actual unfinished series, not a generic substitute.
            return [], None, f"goal target series {target_slug} cannot be safely shown in current dialect {dialect}"
        pool = [x for x in pool if x[3]["content_slug"] != target_slug]
    if len(pool) < 4 and language:
        # Language variants can be sparse; use the app dialect and disclose the language fallback.
        pool = []
        for t in catalog.values():
            if t["dialect"] == dialect and t["content_slug"] not in watched and available(t, now) and not t["premium"]:
                if t["title_id"] not in withdrawn or now < withdrawn[t["title_id"]]:
                    score = sum(genre_counts[g] for g in t["genres_list"])
                    pool.append((score, t["release_date_dt"], t["title_id"], t))
            if target_slug:
                pool = [x for x in pool if x[3]["content_slug"] != target_slug]
    pool.sort(key=lambda x: (-x[0], -x[1].toordinal(), x[2]))
    release_item = None
    if required_release_window:
        release_start, release_end = required_release_window
        release_candidates = [x for x in pool if release_start <= x[1] <= release_end]
        if not release_candidates:
            return [], None, f"no safe available release in the goal window for current dialect {dialect}"
        release_item = release_candidates[0][3]
        pool = [x for x in pool if x[3]["content_slug"] != release_item["content_slug"]]
    pool.sort(key=lambda x: (-x[0], -x[1].toordinal(), x[2]))
    required_item = target_item or release_item
    needed = 3 if required_item else 4
    if genre_counts:
        preferred_genres = sorted(genre_counts, key=lambda g: (-genre_counts[g], g))
        for genre in preferred_genres:
            group = [x for x in pool if genre in x[3]["genres_list"]]
            if len(group) >= needed:
                selected = [x[3] for x in group[:needed]]
                hero = required_item or selected.pop(0)
                return selected[:3], hero, None
    by_genre = defaultdict(list)
    for item in pool:
        for genre in item[3]["genres_list"]:
            by_genre[genre].append(item)
    for genre, group in sorted(by_genre.items(), key=lambda x: (-len(x[1]), x[0])):
        if len(group) >= needed:
            selected = [x[3] for x in group[:needed]]
            hero = required_item or selected.pop(0)
            return selected[:3], hero, None
    recent_start = (now - timedelta(days=30)).date()
    recent = [x[3] for x in pool if recent_start <= x[1] <= now.date()]
    if len(recent) >= needed:
        selected = recent[:needed]
        hero = required_item or selected.pop(0)
        return selected[:3], hero, None
    if len(pool) < needed:
        return [], None, "fewer than four verified available titles in the current dialect"
    if required_item:
        return [], None, "resume target is available, but no permitted homepage row with three safe titles is evidence-backed"
    return [], None, "no permitted homepage row with three safe titles is evidence-backed"


def independently_eligible(goal: dict, state: dict, catalog: dict, episodes: dict, now: datetime):
    """Recheck the goal preconditions from viewer evidence, separately from selection."""
    gid = goal.get("goal_id")
    at = parse_ts(goal.get("started_at")) or now
    events, profile = state.get("events", []), state.get("profile", {})
    billing = [e for e in events if e.get("event") in
               ("purchase_completed", "subscription_renewed", "subscription_lapsed")]
    status = profile.get("subscription_status") or "unknown"
    if billing:
        latest = max(billing, key=lambda e: (e.get("received_at", ""), e.get("event_id", "")))
        if latest["event"] == "subscription_lapsed":
            status = "lapsed"
        elif latest["event"] == "purchase_completed" and latest.get("properties", {}).get("is_trial"):
            status = "trial_active"
        else:
            status = "active"

    if gid in ("G01", "G03"):
        signup = parse_ts(profile.get("signup_at"))
        signup_events = [parse_ts(e.get("received_at")) for e in events if e.get("event") == "signup_completed"]
        signup_events = [t for t in signup_events if t]
        if signup_events and (signup is None or min(signup_events) > signup):
            signup = min(signup_events)
        days = 7 if gid == "G01" else 2
        within = bool(signup and at - timedelta(days=days) <= signup <= at)
        return within and (gid != "G01" or not any(e.get("event") == "play_started" for e in events))
    if gid == "G02":
        return not any(e.get("event") == "episode_completed" for e in events)
    if gid == "G04":
        return status == "trial_active"
    if gid == "G05":
        return status == "never"
    if gid == "G07":
        slug, target_id = goal.get("target_slug"), goal.get("target_title_id")
        target = catalog.get(target_id)
        if not slug or not target or target.get("content_slug") != slug or target.get("content_type") not in ("show", "micro_drama"):
            return False
        starts = [e for e in events if e.get("event") == "play_started" and
                  catalog.get(e.get("properties", {}).get("title_id"), {}).get("content_slug") == slug]
        last_start = max((parse_ts(e.get("received_at")) for e in starts if parse_ts(e.get("received_at"))), default=None)
        completions = sum(1 for e in events if e.get("event") == "episode_completed" and
                          catalog.get(e.get("properties", {}).get("title_id"), {}).get("content_slug") == slug)
        return bool(last_start and at - last_start >= timedelta(days=3) and len(episodes.get(slug, [])) > completions)
    if gid == "G08":
        return status == "active" and any((at - timedelta(days=30)).date() <= t["release_date_dt"] <= at.date()
                                           for t in catalog.values())
    if gid == "G09":
        days = {parse_ts(e["received_at"]).astimezone(IST).date() for e in events
                if e.get("event") == "play_started" and parse_ts(e.get("received_at")) and
                at - timedelta(days=14) <= parse_ts(e["received_at"]) <= at}
        return status == "active" and len(days) <= 1
    if gid == "G12":
        opens = [parse_ts(e.get("received_at")) for e in events if e.get("event") == "app_open"
                 and not e.get("_is_current_trigger") and parse_ts(e.get("received_at"))]
        return not opens or max(opens) < at - timedelta(days=14)
    return False


def verify_home_action(action: dict, goal: dict | None, state: dict, now: datetime,
                       catalog: dict, arms: dict[str, str], withdrawn: dict[str, datetime],
                       episodes: dict | None = None):
    passed, failed = [], []
    def check(name, ok, detail=None):
        (passed if ok else failed).append({"check": name, **({"detail": detail} if detail else {})})
    check("holdout_exclusion", arms.get(action["user_id"]) == "agent")
    supported_signals = {"G01": {"play_started"}, "G02": {"episode_completed"},
                         "G03": {"play_started" if str(goal.get("rule_version", "")).startswith("corrected_at_") else "app_open"},
                         "G04": {"purchase_completed"},
                         "G05": {"purchase_completed"}, "G07": {"play_started"},
                         "G08": {"play_started"}, "G09": {"play_started"}, "G12": {"play_started"}}
    eligible = bool(goal and goal.get("goal_id") in MEASURABLE_GOALS and goal.get("status") == "OPEN"
                    and goal.get("success_event") in supported_signals.get(goal.get("goal_id"), set())
                    and independently_eligible(goal, state, catalog, episodes or {}, now))
    check("goal_eligibility", eligible)
    d = action.get("dialect")
    check("supported_current_app_dialect", d in SUPPORTED_DIALECTS)
    ids = [action.get("hero_title_id")] + [tid for row in action.get("rows", []) for tid in row.get("title_ids", [])]
    slugs = []
    valid = True
    for tid in ids:
        t = catalog.get(tid)
        if not t or t["dialect"] != d or not available(t, now) or (tid in withdrawn and now >= withdrawn[tid]):
            valid = False
            break
        slugs.append(t["content_slug"])
    check("catalogue_dialect_and_availability", valid)
    check("non_premium_content", all(catalog.get(tid) is not None and not catalog[tid]["premium"] for tid in ids))
    check("unique_content_per_page", len(slugs) == len(set(slugs)))
    check("row_minimum", bool(action.get("rows")) and all(len(r.get("title_ids", [])) >= 3 for r in action.get("rows", [])))
    check("row_count_limit", len(action.get("rows", [])) <= 6)
    check("row_title_limit", all(len(r.get("title_ids", [])) <= 10 for r in action.get("rows", [])))
    watched_genres = set()
    for e in state.get("events", []):
        if e.get("event") != "play_started":
            continue
        watched = catalog.get(e.get("properties", {}).get("title_id"))
        if watched:
            watched_genres.update(watched["genres_list"])
    row_type_valid = True
    for row in action.get("rows", []):
        row_titles = [catalog.get(tid) for tid in row.get("title_ids", [])]
        if any(t is None for t in row_titles):
            row_type_valid = False
            break
        genre_sets = [set(t["genres_list"]) for t in row_titles]
        row_type = row.get("row_type")
        if row_type == "because_you_watched":
            row_type_valid &= bool(watched_genres) and all(g & watched_genres for g in genre_sets)
        elif row_type == "genre":
            row_type_valid &= bool(genre_sets and set.intersection(*genre_sets))
        elif row_type == "new_releases":
            start_date = (now - timedelta(days=30)).date()
            row_type_valid &= all(start_date <= t["release_date_dt"] <= now.date() for t in row_titles)
        else:
            row_type_valid = False
    check("row_type_grounded_in_catalogue_and_history", row_type_valid)
    if goal and goal.get("goal_id") == "G07":
        check("resume_target_present", bool(goal.get("target_title_id") in ids and
              catalog.get(goal.get("target_title_id"), {}).get("content_slug") == goal.get("target_slug")))
    if goal and goal.get("goal_id") == "G08":
        start = parse_ts(goal.get("started_at"))
        lower = (start - timedelta(days=30)).date() if start else None
        upper = start.date() if start else None
        has_release = any((t := catalog.get(tid)) is not None and lower <= t["release_date_dt"] <= upper
                          for tid in ids) if start else False
        check("new_release_in_goal_window", has_release)
    check("duplicate_action", not any(d.get("trigger_event_id") == action.get("trigger_event_id")
                                       and d.get("action") == "HOME_PAGE" for d in state.get("decisions", [])))
    return passed, failed


def resolve_dialect(trigger: dict, state: dict):
    app_dialect = trigger.get("app_dialect")
    profile_dialect = state["profile"].get("preferred_dialect")
    deeplink = trigger.get("properties", {}).get("deeplink", "")
    match = re.search(r"ott://c/[^/]+/([^/]+)/title/", deeplink)
    campaign_dialect = match.group(1) if match else None
    conflicts = []
    if profile_dialect and profile_dialect != app_dialect:
        conflicts.append({"source": "profile.preferred_dialect", "value": profile_dialect})
    if campaign_dialect and campaign_dialect != app_dialect:
        conflicts.append({"source": "campaign_link", "value": campaign_dialect})
    # The feed is the current app setting. Never substitute a preference or campaign hint for an unknown setting.
    return (app_dialect if app_dialect in SUPPORTED_DIALECTS else None), "app_setting" if app_dialect in SUPPORTED_DIALECTS else "unknown", conflicts

