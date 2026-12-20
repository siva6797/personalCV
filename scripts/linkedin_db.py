#!/usr/bin/env python3
"""Centralized LinkedIn Content History, Schedule & Analytics Database."""

from __future__ import annotations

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


def seed_baseline_database(repo_root: Path) -> dict:
    """Inspect existing blog posts & social ledger to seed baseline duplicate history."""
    db_path = repo_root / "data" / "linkedin_content_db.json"
    existing_db = load_json(db_path, None)
    if isinstance(existing_db, dict) and isinstance(existing_db.get("posts"), list):
        return existing_db

    posts_dir = repo_root / "content" / "post"
    social_ledger = load_json(repo_root / "data" / "social_ledger.json", {})

    baseline_entries: list[dict] = []
    if posts_dir.exists():
        for folder in sorted(posts_dir.iterdir()):
            if not folder.is_dir() or folder.name.startswith("_"):
                continue
            idx = folder / "index.md"
            if not idx.is_file():
                continue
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

            baseline_entries.append(
                {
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
                    "audit_log": [
                        f"{now_ist_iso()} | Seeded from repository baseline content/post/{folder.name}"
                    ],
                }
            )

    db = {
        "schema_version": "1.0",
        "baseline_note": (
            "Seeded from repository content/post/ archive and data/social_ledger.json. "
            "Native historical LinkedIn posts not in this repo cannot be fetched without "
            "LinkedIn Member Read API permissions."
        ),
        "last_updated_ist": now_ist_iso(),
        "posts": baseline_entries,
    }
    save_json(db_path, db)

    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    if not analytics_path.is_file():
        save_json(analytics_path, default_analytics())

    return db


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
