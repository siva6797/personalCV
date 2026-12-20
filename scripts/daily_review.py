#!/usr/bin/env python3
"""Daily Review & Self-Healing Watchdog for SecureWithSiva.

Audits the entire automated blog pipeline every day:
1. Validates YAML frontmatter, cover images, and secret hygiene across 2026+ posts.
2. Checks whether today's UTC post exists; generates it if --heal is enabled.
3. Checks live site HTTP 200 & OpenGraph tags; triggers NETLIFY_BUILD_HOOK if stale/404.
4. Checks data/social_ledger.json for unshared posts in the last 48 hours and
   distributes them cleanly via distribute_social.py when --heal is enabled.
5. Emits a Markdown Daily Review Report to stdout and $GITHUB_STEP_SUMMARY.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path

import requests
import yaml

from distribute_social import load_ledger
from notify_alerts import send_failure_alert
from share_to_linkedin import DEFAULT_SITE_URL, USER_AGENT, find_latest_post_dir, wait_for_live_url

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"hook\.[a-z0-9]+\.make\.com/[A-Za-z0-9]+"),
    re.compile(r"api\.netlify\.com/build_hooks/[A-Za-z0-9]+"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{15,}"),
]


def audit_posts(posts_dir: Path) -> tuple[list[dict], list[str]]:
    """Validate YAML frontmatter, featured.png, and secret hygiene for 2026+ posts."""
    entries: list[dict] = []
    issues: list[str] = []

    for folder in sorted(posts_dir.iterdir()):
        if not folder.is_dir() or not re.match(r"^20\d{2}-\d{2}-\d{2}-", folder.name):
            continue
        idx = folder / "index.md"
        cover = folder / "featured.png"
        if not idx.is_file():
            issues.append(f"Missing `index.md` in `{folder.name}`")
            continue

        raw = idx.read_text(encoding="utf-8", errors="ignore")
        m = re.match(r"^---\s*\n(.*?)\n---", raw, re.DOTALL)
        if not m:
            issues.append(f"Missing YAML frontmatter in `{folder.name}`")
            continue
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except Exception as exc:
            issues.append(f"Invalid YAML in `{folder.name}`: {exc}")
            continue

        if meta.get("draft") is True:
            issues.append(f"Post `{folder.name}` is marked `draft: true`")

        if not cover.is_file() or cover.stat().st_size < 5000:
            issues.append(f"Missing or undersized `featured.png` in `{folder.name}`")

        for pat in SECRET_PATTERNS:
            if pat.search(raw):
                issues.append(f"Potential secret/token pattern detected in `{folder.name}`")
                break

        entries.append(
            {
                "folder": folder.name,
                "date_prefix": folder.name[:10],
                "title": str(meta.get("title", folder.name)),
                "cover_bytes": cover.stat().st_size if cover.is_file() else 0,
            }
        )

    return entries, issues


def check_live_url(url: str) -> tuple[int, bool]:
    """Return (http_status, has_og_image)."""
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        has_og = 'property="og:image"' in resp.text or "property=og:image" in resp.text
        return resp.status_code, has_og
    except Exception:
        return 0, False


def trigger_netlify_hook(hook_url: str) -> bool:
    """Trigger Netlify production build hook."""
    try:
        resp = requests.post(hook_url, json={}, timeout=15)
        return resp.status_code in (200, 201, 202)
    except Exception as exc:
        print(f"[warn] Netlify build hook failed: {exc}", file=sys.stderr)
        return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Daily review & self-heal for SecureWithSiva.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--base-url", type=str, default=os.environ.get("SITE_BASE_URL", DEFAULT_SITE_URL))
    parser.add_argument("--heal", action="store_true", help="Auto-generate missed posts, trigger Netlify, and share unshared recent posts.")
    parser.add_argument("--dry-run", action="store_true", help="Run read-only audit checks without mutating files or calling external hooks.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root = args.repo_root.resolve()
    posts_dir = repo_root / "content" / "post"
    scripts_dir = repo_root / "scripts"
    ledger_path = repo_root / "data" / "social_ledger.json"
    base_url = args.base_url.rstrip("/")

    now_utc = dt.datetime.now(dt.timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    yesterday_str = (now_utc - dt.timedelta(days=1)).strftime("%Y-%m-%d")

    actions_taken: list[str] = []
    entries, issues = audit_posts(posts_dir)

    # 1. Check today's post; self-heal if missing
    has_today = any(e["date_prefix"] == today_str for e in entries)
    if not has_today:
        if args.heal and not args.dry_run:
            print(f"[heal] No post found for {today_str}; invoking generate_daily_post.py...")
            res = subprocess.run(
                [sys.executable, str(scripts_dir / "generate_daily_post.py"), "--repo-root", str(repo_root)],
                check=False,
            )
            if res.returncode == 0:
                actions_taken.append(f"Generated missing daily post for `{today_str}`.")
                entries, issues = audit_posts(posts_dir)
                has_today = any(e["date_prefix"] == today_str for e in entries)
            else:
                issues.append(f"Self-heal failed generating post for `{today_str}` (exit {res.returncode}).")
        else:
            issues.append(f"No post exists yet for `{today_str}` (UTC).")

    # 2. Check live homepage + latest post on Netlify
    home_status, _ = check_live_url(f"{base_url}/")
    latest_dir = find_latest_post_dir(posts_dir)
    latest_slug = latest_dir.name if latest_dir else ""
    latest_url = f"{base_url}/post/{latest_slug}/" if latest_slug else ""
    latest_status, latest_og = (0, False)
    if latest_url:
        latest_status, latest_og = check_live_url(latest_url)

    netlify_hook = os.environ.get("NETLIFY_BUILD_HOOK", "").strip()
    if latest_url and latest_status != 200 and args.heal and not args.dry_run and netlify_hook:
        print(f"[heal] Latest post returned HTTP {latest_status}; triggering Netlify build hook...")
        if trigger_netlify_hook(netlify_hook):
            actions_taken.append(f"Triggered Netlify build hook for `{latest_slug}`.")
            wait_for_live_url(latest_url, timeout_seconds=180)
            latest_status, latest_og = check_live_url(latest_url)

    if home_status != 200:
        issues.append(f"Homepage `{base_url}/` returned HTTP `{home_status}`.")
    if latest_url and latest_status != 200:
        issues.append(f"Latest post `{latest_url}` returned HTTP `{latest_status}` (still propagating or Netlify build needed).")

    # 3. Check social ledger for unshared posts in the last 48h (yesterday + today)
    ledger = load_ledger(ledger_path)
    recent_folders = [e["folder"] for e in entries if e["date_prefix"] in (yesterday_str, today_str)]
    unshared_recent = [f for f in recent_folders if not ledger.get(f)]

    if unshared_recent and args.heal and not args.dry_run:
        for folder in unshared_recent:
            target_url = f"{base_url}/post/{folder}/"
            st, _ = check_live_url(target_url)
            if st != 200 and netlify_hook:
                trigger_netlify_hook(netlify_hook)
                wait_for_live_url(target_url, timeout_seconds=180)
            print(f"[heal] Distributing unshared post `{folder}`...")
            res = subprocess.run(
                [
                    sys.executable,
                    str(scripts_dir / "distribute_social.py"),
                    "--repo-root",
                    str(repo_root),
                    "--post-dir",
                    str(posts_dir / folder),
                    "--platforms",
                    "all",
                ],
                check=False,
            )
            if res.returncode == 0:
                actions_taken.append(f"Distributed `{folder}` to configured social channels.")
            else:
                issues.append(f"Social distribution failed for `{folder}` (exit {res.returncode}).")
        ledger = load_ledger(ledger_path)
        unshared_recent = [f for f in recent_folders if not ledger.get(f)]

    # 4. Build Markdown Daily Review Report
    status_emoji = "PASS" if not issues else "ATTENTION NEEDED"
    report_lines = [
        f"## Daily Automation Review ({today_str} UTC) — {status_emoji}",
        "",
        f"- **Indexed 2026+ Posts:** {len(entries)}",
        f"- **Today's Post (`{today_str}`):** {'Present' if has_today else 'Missing'}",
        f"- **Live Homepage (`{base_url}/`):** HTTP `{home_status}`",
        f"- **Latest Post (`{latest_slug}`):** HTTP `{latest_status}` (OpenGraph image tag: `{latest_og}`)",
        f"- **Unshared Recent Posts (48h):** {len(unshared_recent)}"
        + (f" ({', '.join(unshared_recent)})" if unshared_recent else ""),
    ]

    if actions_taken:
        report_lines.append("")
        report_lines.append("### Self-Healing Actions Taken")
        for act in actions_taken:
            report_lines.append(f"- {act}")

    if issues:
        report_lines.append("")
        report_lines.append("### Issues Found")
        for iss in issues:
            report_lines.append(f"- {iss}")
    else:
        report_lines.append("")
        report_lines.append("### Result")
        report_lines.append("- All checks passed cleanly.")

    report = "\n".join(report_lines) + "\n"
    print(report)

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(report)

    if issues and not args.dry_run:
        send_failure_alert(f"Daily Blog Automation Review Alert ({today_str} UTC)", issues)

    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
