#!/usr/bin/env python3
"""Centralized LinkedIn Content History, Schedule & Analytics Database."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

VALID_STATUSES = [
    "Research Pending",
    "Research Completed",
    "Content Generated",
    "Image Generated",
    "Quality Review Pending",
    "Revision Required",
    "Approved",
    "Scheduled",
    "Published Successfully",
    "Publishing Failed",
    "Performance Tracking",
]

CATEGORIES = {
    1: {
        "key": "trending_cyber_tech",
        "label": "Trending Cybersecurity & Cyber Technology",
        "slot": 1,
    },
    2: {
        "key": "vulnerabilities_cve_research",
        "label": "Recent Vulnerabilities, CVEs & Security Research",
        "slot": 2,
    },
    3: {
        "key": "tools_ai_kali",
        "label": "Emerging Cybersecurity Tools, AI & Kali Linux",
        "slot": 3,
    },
}

DEFAULT_IST_SLOTS = {
    "weekday": {1: "09:00", 2: "14:00", 3: "19:30"},
    "weekend": {1: "10:00", 2: "15:00", 3: "20:00"},
}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how",
    "in", "into", "is", "it", "its", "of", "on", "or", "that", "the", "this",
    "to", "with", "your", "why", "what", "when", "new", "using", "via",
    "cybersecurity", "security", "cyber", "attack", "vulnerability",
}


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def now_ist_iso() -> str:
    return now_ist().strftime("%Y-%m-%dT%H:%M:%S+05:30")


def extract_cves(text: str) -> list[str]:
    return sorted(set(re.findall(r"\bCVE-\d{4}-\d{4,7}\b", text or "", re.IGNORECASE)))


def tokenize_keywords(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
    return {t for t in tokens if t not in STOPWORDS}


def make_topic_id(category_key: str, title: str, date_str: str) -> str:
    digest = hashlib.sha1(f"{category_key}:{title.lower().strip()}".encode("utf-8")).hexdigest()[:8]
    return f"{date_str}-{category_key[:8]}-{digest}"


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def default_analytics() -> dict:
    return {
        "timezone": "Asia/Kolkata (IST, UTC+5:30)",
        "analytics_api_available": False,
        "analytics_note": (
            "Live LinkedIn profile impression/engagement APIs (r_member_postAnalytics) require "
            "restricted LinkedIn Partner permissions or manual analytics import. Initial schedule uses "
            "IST + US/EU overlap spacing and updates automatically if metrics are recorded."
        ),
        "recommended_slots": DEFAULT_IST_SLOTS,
        "slot_performance": {
            "1": {"posts": 0, "total_impressions": 0, "total_engagements": 0},
            "2": {"posts": 0, "total_impressions": 0, "total_engagements": 0},
            "3": {"posts": 0, "total_impressions": 0, "total_engagements": 0},
        },
        "last_refined": None,
    }


def compute_recommended_schedule(date_ist: dt.date, analytics: dict) -> dict[int, str]:
    """Compute IST HH:MM slots for today (weekday vs weekend) refined by analytics if available."""
    is_weekend = date_ist.weekday() >= 5
    day_type = "weekend" if is_weekend else "weekday"
    base_slots = dict(
        (analytics.get("recommended_slots") or DEFAULT_IST_SLOTS).get(day_type, DEFAULT_IST_SLOTS[day_type])
    )
    # Normalize int keys
    slots = {int(k): str(v) for k, v in base_slots.items()}
    return {
        1: f"{date_ist.isoformat()}T{slots.get(1, '09:00')}:00+05:30",
        2: f"{date_ist.isoformat()}T{slots.get(2, '14:00')}:00+05:30",
        3: f"{date_ist.isoformat()}T{slots.get(3, '19:30')}:00+05:30",
    }


def _parse_blog_entry(folder: Path, social_ledger: dict) -> dict | None:
    """Build a baseline history record from one Hugo blog folder."""
    idx = folder / "index.md"
    if not idx.is_file():
        return None
    raw = idx.read_text(encoding="utf-8", errors="ignore")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.DOTALL)
    meta = {}
    body = raw
    if m:
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except Exception:
            meta = {}
        body = m.group(2)

    title = str(meta.get("title", folder.name)).strip()
    summary = str(meta.get("summary", "")).strip()
    date_val = str(meta.get("date", ""))[:10] or "2024-01-01"
    cves = extract_cves(f"{title} {summary} {body}")
    kws = sorted(tokenize_keywords(f"{title} {summary}"))[:24]
    shared_info = social_ledger.get(folder.name, {})
    is_shared = bool(shared_info.get("linkedin"))

    return {
        "topic_id": make_topic_id("baseline_blog", title, date_val),
        "category": "baseline_archive",
        "slot": 0,
        "title": title,
        "summary": summary,
        "cve_ids": cves,
        "tool_names": [],
        "keywords": kws,
        "research_date": date_val,
        "creation_date": date_val,
        "status": "Published Successfully" if is_shared else "Baseline Archive",
        "linkedin_post_url": None,
        "published_at": shared_info.get("linkedin") if is_shared else None,
        "source_folder": folder.name,
        "sources": [],
        "scores": None,
        "audit_log": [f"{now_ist_iso()} | Synced from repository blog content/post/{folder.name}"],
    }


def seed_baseline_database(repo_root: Path) -> dict:
    """Seed baseline history and incrementally sync any newly published content/post/ folders."""
    db_path = repo_root / "data" / "linkedin_content_db.json"
    posts_dir = repo_root / "content" / "post"
    social_ledger = load_json(repo_root / "data" / "social_ledger.json", {})

    existing_db = load_json(db_path, None)
    is_initial = not (isinstance(existing_db, dict) and isinstance(existing_db.get("posts"), list))
    db = (
        {
            "schema_version": "1.0",
            "baseline_note": (
                "Seeded from repository content/post/ archive and data/social_ledger.json. "
                "Native historical LinkedIn posts not in this repo cannot be fetched without "
                "LinkedIn Member Read API permissions."
            ),
            "last_updated_ist": now_ist_iso(),
            "posts": [],
        }
        if is_initial
        else existing_db
    )

    known_folders = {str(p.get("source_folder", "")).strip() for p in db.get("posts", []) if p.get("source_folder")}
    known_ids = {str(p.get("topic_id", "")).strip() for p in db.get("posts", []) if p.get("topic_id")}
    added = 0

    if posts_dir.exists():
        for folder in sorted(posts_dir.iterdir()):
            if not folder.is_dir() or folder.name.startswith("_"):
                continue
            if folder.name in known_folders:
                continue
            entry = _parse_blog_entry(folder, social_ledger)
            if not entry or entry["topic_id"] in known_ids:
                continue
            db["posts"].append(entry)
            known_folders.add(folder.name)
            known_ids.add(entry["topic_id"])
            added += 1

    if is_initial or added > 0:
        db["last_updated_ist"] = now_ist_iso()
        save_json(db_path, db)

    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    if not analytics_path.is_file():
        save_json(analytics_path, default_analytics())

    return db


def refine_schedule_from_analytics(analytics: dict) -> dict:
    """Adjust weekday/weekend IST slots toward highest engagement-rate observed windows."""
    time_perf = analytics.get("time_window_performance") or {}
    rec = analytics.setdefault(
        "recommended_slots",
        {
            "weekday": dict(DEFAULT_IST_SLOTS["weekday"]),
            "weekend": dict(DEFAULT_IST_SLOTS["weekend"]),
        },
    )
    changed = False
    for day_type in ("weekday", "weekend"):
        day_map = time_perf.get(day_type) or {}
        rec_day = rec.setdefault(day_type, dict(DEFAULT_IST_SLOTS[day_type]))
        for slot_str in ("1", "2", "3"):
            windows = day_map.get(slot_str) or {}
            best_hhmm = None
            best_rate = -1.0
            for hhmm, stats in windows.items():
                posts = int(stats.get("posts", 0))
                imps = int(stats.get("impressions", 0))
                engs = int(stats.get("engagements", 0))
                if posts >= 2 and imps >= 100:
                    rate = engs / imps
                    if rate > best_rate:
                        best_rate = rate
                        best_hhmm = hhmm
            if best_hhmm and rec_day.get(slot_str) != best_hhmm:
                rec_day[slot_str] = best_hhmm
                changed = True
    if changed:
        analytics["last_refined"] = now_ist_iso()
    return analytics


def import_analytics_csv(repo_root: Path, csv_path: Path | None = None) -> tuple[dict, int]:
    """Ingest Creator Analytics CSV metrics into data/linkedin_analytics.json & refine slots."""
    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    analytics = load_json(analytics_path, default_analytics())
    target_csv = csv_path or (repo_root / "data" / "linkedin_metrics_import.csv")
    if not target_csv.is_file():
        return analytics, 0

    seen = set(analytics.get("imported_metric_keys") or [])
    slot_perf = analytics.setdefault("slot_performance", default_analytics()["slot_performance"])
    win_perf = analytics.setdefault("time_window_performance", {"weekday": {}, "weekend": {}})
    imported = 0

    with target_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            slot_raw = norm.get("slot") or norm.get("post_slot") or ""
            slot_num = re.sub(r"[^123]", "", slot_raw)[:1]
            if slot_num not in ("1", "2", "3"):
                continue

            date_raw = norm.get("date") or norm.get("published_at") or ""
            day_type = norm.get("day_type", "").lower()
            if day_type not in ("weekday", "weekend"):
                try:
                    d_obj = dt.date.fromisoformat(date_raw[:10])
                    day_type = "weekend" if d_obj.weekday() >= 5 else "weekday"
                except Exception:
                    day_type = "weekday"

            hhmm = norm.get("time_ist") or norm.get("hhmm") or ""
            if not re.match(r"^\d{2}:\d{2}$", hhmm):
                m_t = re.search(r"T(\d{2}:\d{2})", date_raw)
                hhmm = m_t.group(1) if m_t else DEFAULT_IST_SLOTS[day_type][int(slot_num)]

            impressions = int(float(norm.get("impressions") or 0))
            if norm.get("engagements"):
                engagements = int(float(norm["engagements"]))
            else:
                engagements = (
                    int(float(norm.get("likes") or norm.get("reactions") or 0))
                    + int(float(norm.get("comments") or 0))
                    + int(float(norm.get("reposts") or norm.get("shares") or 0))
                )

            sig = hashlib.sha1(f"{date_raw}|{slot_num}|{hhmm}|{impressions}|{engagements}".encode("utf-8")).hexdigest()[:12]
            if sig in seen:
                continue
            seen.add(sig)

            sp = slot_perf.setdefault(slot_num, {"posts": 0, "total_impressions": 0, "total_engagements": 0})
            sp["posts"] = int(sp.get("posts", 0)) + 1
            sp["total_impressions"] = int(sp.get("total_impressions", 0)) + impressions
            sp["total_engagements"] = int(sp.get("total_engagements", 0)) + engagements

            slot_windows = win_perf.setdefault(day_type, {}).setdefault(slot_num, {})
            w = slot_windows.setdefault(hhmm, {"posts": 0, "impressions": 0, "engagements": 0})
            w["posts"] += 1
            w["impressions"] += impressions
            w["engagements"] += engagements
            imported += 1

    if imported > 0:
        analytics["imported_metric_keys"] = sorted(seen)[-500:]
        analytics["analytics_note"] = (
            f"Updated with {sum(int(v.get('posts', 0)) for v in slot_perf.values())} imported Creator Analytics posts; "
            "IST slots refine automatically when any time window shows higher engagement rate (>=2 posts)."
        )
        analytics = refine_schedule_from_analytics(analytics)
        save_json(analytics_path, analytics)

    return analytics, imported


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def find_overlap_conflicts(
    candidate_title: str,
    candidate_summary: str,
    candidate_cves: list[str],
    candidate_tools: list[str],
    db: dict,
    ignore_topic_id: str | None = None,
) -> list[str]:
    """Detect duplicate CVEs, duplicate tools, or high concept overlap against DB."""
    conflicts: list[str] = []
    cand_kws = tokenize_keywords(f"{candidate_title} {candidate_summary}")
    cand_cve_set = {c.upper() for c in candidate_cves}
    cand_tool_set = {t.lower().strip() for t in candidate_tools if t.strip()}

    for entry in db.get("posts", []):
        if ignore_topic_id and entry.get("topic_id") == ignore_topic_id:
            continue
        prev_title = str(entry.get("title", ""))
        prev_cves = {c.upper() for c in entry.get("cve_ids", [])}
        if cand_cve_set & prev_cves:
            conflicts.append(
                f"Duplicate CVE {sorted(cand_cve_set & prev_cves)} already covered in '{prev_title}'"
            )
            continue

        prev_tools = {t.lower().strip() for t in entry.get("tool_names", []) if t.strip()}
        if cand_tool_set & prev_tools:
            conflicts.append(
                f"Duplicate tool {sorted(cand_tool_set & prev_tools)} already covered in '{prev_title}'"
            )
            continue

        prev_kws = set(entry.get("keywords", [])) | tokenize_keywords(
            f"{prev_title} {entry.get('summary', '')}"
        )
        sim = jaccard_similarity(cand_kws, prev_kws)
        if sim >= 0.45:
            conflicts.append(
                f"High topic similarity ({sim:.0%}) with existing post '{prev_title}'"
            )

    return conflicts
