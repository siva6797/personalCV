#!/usr/bin/env python3
"""Multi-source daily cybersecurity researcher for the 3-post LinkedIn engine."""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import re
import sys
from typing import Any

import feedparser
import requests

from linkedin_db import extract_cves, find_overlap_conflicts, tokenize_keywords

USER_AGENT = "SecureWithSiva-Researcher/2.0 (+https://securewithsiva.website/)"
TIMEOUT = 12

CATEGORY_RSS_FEEDS = {
    "trending_cyber_tech": [
        ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", 12),
        ("BleepingComputer", "https://www.bleepingcomputer.com/feed/", 10),
        ("SecurityWeek", "https://feeds.feedburner.com/securityweek", 10),
        ("Dark Reading", "https://www.darkreading.com/rss.xml", 12),
        ("Krebs on Security", "https://krebsonsecurity.com/feed/", 6),
        ("Microsoft Security Blog", "https://www.microsoft.com/en-us/security/blog/feed/", 8),
        ("Google Cloud Security", "https://cloudblog.withgoogle.com/topics/threat-intelligence/rss/", 8),
        ("AWS Security Blog", "https://aws.amazon.com/blogs/security/feed/", 8),
    ],
    "vulnerabilities_cve_research": [
        ("Palo Alto Unit 42", "https://unit42.paloaltonetworks.com/feed/", 8),
        ("CrowdStrike Research", "https://www.crowdstrike.com/blog/feed/", 8),
        ("SANS ISC Diary", "https://isc.sans.edu/rssfeed.xml", 8),
        ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", 12),
        ("BleepingComputer", "https://www.bleepingcomputer.com/feed/", 10),
    ],
    "tools_ai_kali": [
        ("Kali Linux Official", "https://www.kali.org/rss.xml", 8),
        ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", 12),
        ("Google Cloud Security", "https://cloudblog.withgoogle.com/topics/threat-intelligence/rss/", 8),
        ("Microsoft Security Blog", "https://www.microsoft.com/en-us/security/blog/feed/", 8),
        ("Dark Reading", "https://www.darkreading.com/rss.xml", 10),
    ],
}

CISA_KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
NIST_NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"


def _clean_text(raw: str) -> str:
    txt = html.unescape(raw or "")
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _parse_date_utc(raw_date: str) -> dt.datetime | None:
    if not raw_date:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(raw_date)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        pass
    try:
        iso = raw_date.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def _freshness_label(pub_dt: dt.datetime | None, now_utc: dt.datetime) -> tuple[str, int]:
    if not pub_dt:
        return "unknown_date", 999
    age_hours = max(0, int((now_utc - pub_dt).total_seconds() // 3600))
    if age_hours <= 72:
        return "breaking_72h", age_hours
    return "renewed_or_older", age_hours


def fetch_cisa_kev(limit: int = 12) -> list[dict]:
    items: list[dict] = []
    now_utc = dt.datetime.now(dt.timezone.utc)
    try:
        r = requests.get(CISA_KEV_URL, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        r.raise_for_status()
        vulns = r.json().get("vulnerabilities", [])
        vulns.sort(key=lambda v: v.get("dateAdded", ""), reverse=True)
        for v in vulns[:limit]:
            cve = v.get("cveID", "")
            date_added = v.get("dateAdded", "")
            pub_dt = _parse_date_utc(f"{date_added}T00:00:00Z") if date_added else None
            freshness, age_h = _freshness_label(pub_dt, now_utc)
            items.append(
                {
                    "source": "CISA KEV",
                    "authoritative": True,
                    "title": f"{cve}: {v.get('vendorProject', '')} {v.get('product', '')} - {v.get('vulnerabilityName', '')}".strip(),
                    "url": f"https://nvd.nist.gov/vuln/detail/{cve}" if cve else "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                    "published_date": date_added,
                    "freshness": freshness,
                    "age_hours": age_h,
                    "cves": [cve] if cve else [],
                    "exploited_in_wild": True,
                    "summary": f"{v.get('shortDescription', '')} Required Action: {v.get('requiredAction', '')}".strip(),
                }
            )
    except Exception as exc:
        print(f"[warn] CISA KEV fetch failed: {exc}", file=sys.stderr)
    return items


def fetch_nist_nvd(limit: int = 12) -> list[dict]:
    items: list[dict] = []
    now_utc = dt.datetime.now(dt.timezone.utc)
    start = (now_utc - dt.timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S.000")
    end = now_utc.strftime("%Y-%m-%dT%H:%M:%S.000")
    try:
        r = requests.get(
            NIST_NVD_URL,
            params={"pubStartDate": start, "pubEndDate": end, "resultsPerPage": limit},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        for wrap in r.json().get("vulnerabilities", []):
            cve_obj = wrap.get("cve", {})
            cve_id = cve_obj.get("id", "")
            descs = [d.get("value", "") for d in cve_obj.get("descriptions", []) if d.get("lang") == "en"]
            desc = descs[0] if descs else ""
            metrics = cve_obj.get("metrics", {})
            cvss_score = None
            severity = ""
            for metric_key in ("cvssMetricV31", "cvssMetricV30", "cvssMetricV40"):
                m_list = metrics.get(metric_key) or []
                if m_list:
                    cvss_data = m_list[0].get("cvssData", {})
                    cvss_score = cvss_data.get("baseScore")
                    severity = cvss_data.get("baseSeverity", "")
                    break
            pub_raw = cve_obj.get("published", "")
            pub_dt = _parse_date_utc(pub_raw)
            freshness, age_h = _freshness_label(pub_dt, now_utc)
            items.append(
                {
                    "source": "NIST NVD",
                    "authoritative": True,
                    "title": f"{cve_id} ({severity or 'CVE'} {cvss_score or ''}): {desc[:90]}".strip(),
                    "url": f"https://nvd.nist.gov/vuln/detail/{cve_id}",
                    "published_date": pub_raw[:10],
                    "freshness": freshness,
                    "age_hours": age_h,
                    "cves": [cve_id] if cve_id else [],
                    "cvss_score": cvss_score,
                    "severity": severity,
                    "summary": desc[:420],
                }
            )
    except Exception as exc:
        print(f"[warn] NIST NVD fetch failed: {exc}", file=sys.stderr)
    return items


def fetch_github_trending_security(limit: int = 8) -> list[dict]:
    """Search recently active/starred cybersecurity, pentesting, and AI-security repos."""
    items: list[dict] = []
    now_utc = dt.datetime.now(dt.timezone.utc)
    since = (now_utc - dt.timedelta(days=21)).strftime("%Y-%m-%d")
    queries = [
        f"topic:cybersecurity pushed:>{since}",
        f"topic:penetration-testing pushed:>{since}",
        f"topic:ai-security pushed:>{since}",
    ]
    seen_urls: set[str] = set()
    for q in queries:
        try:
            r = requests.get(
                "https://api.github.com/search/repositories",
                params={"q": q, "sort": "stars", "order": "desc", "per_page": limit},
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
                timeout=TIMEOUT,
            )
            if r.status_code != 200:
                continue
            for repo in r.json().get("items", []):
                url = repo.get("html_url", "")
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                pushed_at = repo.get("pushed_at", "")
                pub_dt = _parse_date_utc(pushed_at)
                freshness, age_h = _freshness_label(pub_dt, now_utc)
                items.append(
                    {
                        "source": "GitHub Security Repo",
                        "authoritative": True,
                        "title": f"{repo.get('full_name')} ({repo.get('stargazers_count', 0)} stars): {repo.get('description') or 'Security tool'}",
                        "url": url,
                        "published_date": pushed_at[:10],
                        "freshness": freshness,
                        "age_hours": age_h,
                        "cves": [],
                        "tool_name": repo.get("name", ""),
                        "stars": repo.get("stargazers_count", 0),
                        "language": repo.get("language") or "Multi",
                        "summary": f"{repo.get('description') or ''} | Topics: {', '.join(repo.get('topics', [])[:6])}".strip(),
                    }
                )
        except Exception as exc:
            print(f"[warn] GitHub search failed ({q}): {exc}", file=sys.stderr)
    items.sort(key=lambda x: (x["age_hours"] > 72, -x.get("stars", 0)))
    return items[:15]


def fetch_rss_for_category(category_key: str) -> list[dict]:
    items: list[dict] = []
    now_utc = dt.datetime.now(dt.timezone.utc)
    for source_name, url, limit in CATEGORY_RSS_FEEDS.get(category_key, []):
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries[:limit]:
                title = _clean_text(getattr(entry, "title", ""))
                link = getattr(entry, "link", "").strip()
                summary = _clean_text(
                    getattr(entry, "summary", "") or getattr(entry, "description", "")
                )[:450]
                raw_pub = getattr(entry, "published", "") or getattr(entry, "updated", "")
                pub_dt = _parse_date_utc(raw_pub)
                freshness, age_h = _freshness_label(pub_dt, now_utc)
                if not title or not link:
                    continue
                cves = extract_cves(f"{title} {summary}")
                items.append(
                    {
                        "source": source_name,
                        "authoritative": True,
                        "title": title,
                        "url": link,
                        "published_date": pub_dt.strftime("%Y-%m-%d") if pub_dt else raw_pub[:16],
                        "freshness": freshness,
                        "age_hours": age_h,
                        "cves": cves,
                        "summary": summary,
                    }
                )
        except Exception as exc:
            print(f"[warn] RSS fetch failed for {source_name}: {exc}", file=sys.stderr)
    return items


def annotate_corroboration(items: list[dict]) -> list[dict]:
    """Attach cross-source corroboration links when >=2 credible sources cover the same CVE or topic."""
    for idx, item in enumerate(items):
        kws_a = tokenize_keywords(item["title"])
        cves_a = set(item.get("cves", []))
        corroborating: list[str] = []
        for jdx, other in enumerate(items):
            if idx == jdx or other["source"] == item["source"]:
                continue
            cves_b = set(other.get("cves", []))
            if cves_a and (cves_a & cves_b):
                corroborating.append(f"{other['source']}: {other['url']}")
                continue
            kws_b = tokenize_keywords(other["title"])
            if len(kws_a & kws_b) >= 4:
                corroborating.append(f"{other['source']}: {other['url']}")
        item["corroborated_urls"] = list(dict.fromkeys(corroborating))[:3]
        item["source_count"] = 1 + len(item["corroborated_urls"])
    return items


def collect_category_research(db: dict) -> dict[str, list[dict]]:
    """Collect, corroborate, and duplicate-filter fresh research per daily category."""
    cat1_raw = fetch_rss_for_category("trending_cyber_tech")
    cat2_raw = fetch_cisa_kev(12) + fetch_nist_nvd(12) + fetch_rss_for_category("vulnerabilities_cve_research")
    cat3_raw = fetch_github_trending_security(6) + fetch_rss_for_category("tools_ai_kali")

    # Filter CVE-focused items preferentially for category 2, AI/tools for category 3
    pools: dict[str, list[dict]] = {
        "trending_cyber_tech": cat1_raw,
        "vulnerabilities_cve_research": [
            x for x in cat2_raw
            if x.get("cves") or any(w in x["title"].lower() for w in ("cve", "zero-day", "vulnerability", "flaw", "rce", "exploit", "advisory"))
        ] or cat2_raw,
        "tools_ai_kali": [
            x for x in cat3_raw
            if x.get("tool_name") or any(w in (x["title"] + " " + x["summary"]).lower() for w in ("kali", "tool", "open-source", "github", "ai ", "llm", "scanner", "framework", "pentest", "agent"))
        ] or cat3_raw,
    }

    filtered: dict[str, list[dict]] = {}
    for cat_key, raw_items in pools.items():
        annotate_corroboration(raw_items)
        unique_items: list[dict] = []
        seen_links: set[str] = set()
        for item in raw_items:
            if item["url"] in seen_links:
                continue
            seen_links.add(item["url"])
            tool_list = [item["tool_name"]] if item.get("tool_name") else []
            conflicts = find_overlap_conflicts(
                candidate_title=item["title"],
                candidate_summary=item["summary"],
                candidate_cves=item.get("cves", []),
                candidate_tools=tool_list,
                db=db,
            )
            if conflicts:
                continue
            unique_items.append(item)

        # Rank: breaking <=72h first, then multi-source corroborated, then freshest age
        unique_items.sort(
            key=lambda x: (
                0 if x["freshness"] == "breaking_72h" else 1,
                -x.get("source_count", 1),
                x.get("age_hours", 999),
            )
        )
        filtered[cat_key] = unique_items[:20]

    return filtered
