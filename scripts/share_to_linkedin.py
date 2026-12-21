#!/usr/bin/env python3
"""Share a newly published Hugo blog post to LinkedIn.

Supports two modes from GitHub Actions:
1. Direct LinkedIn Posts API (set LINKEDIN_ACCESS_TOKEN; optional LINKEDIN_AUTHOR_URN).
2. Automation webhook such as Zapier, Make, or n8n (set LINKEDIN_WEBHOOK_URL).

If neither secret is configured, exits cleanly with instructions so the
daily blog workflow continues uninterrupted.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

import requests
import yaml

USER_AGENT = "SecureWithSiva-LinkedInSharer/1.0 (+https://securewithsiva.website/)"
DEFAULT_SITE_URL = "https://securewithsiva.website"
DEFAULT_LINKEDIN_VERSION = "202610"


def find_latest_post_dir(posts_dir: Path) -> Optional[Path]:
    """Return the most recently dated YYYY-MM-DD-* post bundle directory."""
    dated_dirs = [
        p
        for p in posts_dir.iterdir()
        if p.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}-", p.name) and (p / "index.md").is_file()
    ]
    if not dated_dirs:
        return None
    dated_dirs.sort(key=lambda p: p.name, reverse=True)
    return dated_dirs[0]


def parse_post_bundle(post_dir: Path, base_url: str) -> dict:
    """Read frontmatter, body takeaways, cover image path, and live URL."""
    index_path = post_dir / "index.md"
    raw = index_path.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.DOTALL)
    if not match:
        raise ValueError(f"Invalid Hugo frontmatter in {index_path}")

    meta = yaml.safe_load(match.group(1)) or {}
    body = match.group(2).strip()

    slug_path = post_dir.name
    clean_base = base_url.rstrip("/")
    post_url = f"{clean_base}/post/{slug_path}/"

    cover_path = post_dir / "featured.png"
    if not cover_path.is_file():
        cover_path = post_dir / "featured.jpg"
    cover_url = f"{post_url}{cover_path.name}" if cover_path.is_file() else ""

    # Extract bullet points from "Key Takeaways" if present
    takeaways: list[str] = []
    kt_match = re.search(
        r"###\s+Key Takeaways\s*\n(.*?)(?:\n###|\n\{\{%|$)",
        body,
        re.DOTALL | re.IGNORECASE,
    )
    if kt_match:
        for line in kt_match.group(1).splitlines():
            cleaned = re.sub(r"^[-*]\s+", "", line.strip())
            cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
            if cleaned:
                takeaways.append(cleaned)

    return {
        "title": str(meta.get("title", post_dir.name)).strip(),
        "subtitle": str(meta.get("subtitle", "")).strip(),
        "summary": str(meta.get("summary", "")).strip(),
        "slot": int(meta.get("slot", 1)) if str(meta.get("slot", "")).isdigit() else 1,
        "slot_category": str(meta.get("slot_category", "")).strip(),
        "tags": [str(t).strip() for t in (meta.get("tags") or []) if str(t).strip()],
        "url": post_url,
        "cover_path": cover_path if cover_path.is_file() else None,
        "cover_url": cover_url,
        "takeaways": takeaways[:3],
    }


def build_commentary(post: dict) -> str:
    """Build a high-reach LinkedIn post (15k network style) within LinkedIn's 3,000-char limit."""
    title = post["title"]
    subtitle = post["subtitle"]
    hook = f"{title} — {subtitle}" if subtitle and len(title) + len(subtitle) + 3 <= 200 else title

    parts = [hook]
    if post["summary"]:
        summary_clean = re.sub(r"\*\*(.*?)\*\*", r"\1", post["summary"])
        parts.append(summary_clean)

    if post["takeaways"]:
        bullets = "\n".join(f"• {item}" for item in post["takeaways"])
        parts.append(f"Key technical takeaways:\n{bullets}")

    parts.append(
        "Save the visual diagram & read the full breakdown with defensive code checks:\n"
        f"{post['url']}"
    )
    parts.append("How is your security or engineering team addressing this risk right now?")

    seen: set[str] = set()
    hashtags: list[str] = []

    def _push_tag(raw_tag: str) -> None:
        alnum = re.sub(r"[^A-Za-z0-9]", "", raw_tag)
        if alnum and alnum.lower() not in seen and len(hashtags) < 5:
            seen.add(alnum.lower())
            hashtags.append(f"#{alnum}")

    for cve in re.findall(r"CVE-\d{4}-\d{4,7}", f"{title} {post['summary']}", re.IGNORECASE):
        _push_tag(cve)
    for tag in post["tags"]:
        _push_tag(tag)

    slot_defaults = {
        "trending_cyber_tech": ("#CyberSecurity", "#InfoSec", "#CloudSecurity", "#DevSecOps", "#ZeroTrust"),
        "vulnerabilities_cve_research": ("#CyberSecurity", "#VulnerabilityManagement", "#ThreatIntel", "#AppSec", "#IncidentResponse"),
        "tools_ai_kali": ("#CyberSecurity", "#AISecurity", "#EthicalHacking", "#KaliLinux", "#PenTesting"),
    }.get(post.get("slot_category", ""), ("#CyberSecurity", "#InfoSec", "#CloudSecurity", "#DevSecOps", "#ThreatIntel"))
    for extra in slot_defaults:
        _push_tag(extra)

    parts.append(" ".join(hashtags[:5]))
    commentary = "\n\n".join(p for p in parts if p)
    return commentary[:2900]


def wait_for_live_url(url: str, timeout_seconds: int = 180) -> bool:
    """Poll the deployed blog URL until it returns HTTP 200 or times out."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
            if resp.status_code == 200:
                print(f"[ok] Live post reachable: {url}")
                return True
        except Exception:
            pass
        print(f"[info] Waiting for site deploy ({url})...")
        time.sleep(15)
    print(f"[warn] Timed out waiting for {url}; proceeding with LinkedIn share anyway.")
    return False


def resolve_linkedin_author(access_token: str) -> str:
    """Resolve personal author URN via OpenID userinfo when LINKEDIN_AUTHOR_URN is unset."""
    explicit = os.environ.get("LINKEDIN_AUTHOR_URN", "").strip()
    if explicit:
        return explicit

    resp = requests.get(
        "https://api.linkedin.com/v2/userinfo",
        headers={
            "Authorization": f"Bearer {access_token}",
            "User-Agent": USER_AGENT,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"Could not auto-detect LinkedIn author URN via /v2/userinfo "
            f"(HTTP {resp.status_code}: {resp.text}). Set LINKEDIN_AUTHOR_URN explicitly "
            f"(e.g. urn:li:person:YOUR_ID or urn:li:organization:YOUR_ORG_ID)."
        )
    sub = (resp.json() or {}).get("sub", "").strip()
    if not sub:
        raise RuntimeError("LinkedIn /v2/userinfo response did not contain 'sub'.")
    return f"urn:li:person:{sub}"


def upload_linkedin_image(
    access_token: str,
    author_urn: str,
    image_path: Path,
    api_version: str,
) -> Optional[str]:
    """Upload featured cover image to LinkedIn Images API and return image URN."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Linkedin-Version": api_version,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    init_resp = requests.post(
        "https://api.linkedin.com/rest/images?action=initializeUpload",
        headers=headers,
        json={"initializeUploadRequest": {"owner": author_urn}},
        timeout=20,
    )
    if init_resp.status_code not in (200, 201):
        print(
            f"[warn] LinkedIn image initializeUpload failed ({init_resp.status_code}): {init_resp.text}",
            file=sys.stderr,
        )
        return None

    value = (init_resp.json() or {}).get("value", {})
    upload_url = value.get("uploadUrl")
    image_urn = value.get("image")
    if not upload_url or not image_urn:
        print("[warn] LinkedIn initializeUpload returned incomplete data.", file=sys.stderr)
        return None

    put_resp = requests.put(
        upload_url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/octet-stream",
            "User-Agent": USER_AGENT,
        },
        data=image_path.read_bytes(),
        timeout=30,
    )
    if put_resp.status_code not in (200, 201):
        print(
            f"[warn] LinkedIn image binary upload failed ({put_resp.status_code}): {put_resp.text}",
            file=sys.stderr,
        )
        return None

    return image_urn


def publish_to_linkedin_api(post: dict, commentary: str, access_token: str) -> None:
    """Publish an article link post via LinkedIn's versioned Posts API."""
    api_version = os.environ.get("LINKEDIN_API_VERSION", DEFAULT_LINKEDIN_VERSION).strip()
    author_urn = resolve_linkedin_author(access_token)

    thumbnail_urn: Optional[str] = None
    if post["cover_path"] is not None:
        thumbnail_urn = upload_linkedin_image(
            access_token=access_token,
            author_urn=author_urn,
            image_path=post["cover_path"],
            api_version=api_version,
        )

    article_payload = {
        "source": post["url"],
        "title": post["title"][:200],
        "description": (post["summary"] or post["subtitle"] or post["title"])[:400],
    }
    if thumbnail_urn:
        article_payload["thumbnail"] = thumbnail_urn

    payload = {
        "author": author_urn,
        "commentary": commentary,
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "content": {"article": article_payload},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }

    resp = requests.post(
        "https://api.linkedin.com/rest/posts",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Linkedin-Version": api_version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        json=payload,
        timeout=20,
    )
    if resp.status_code not in (200, 201):
        raise RuntimeError(
            f"LinkedIn Posts API failed (HTTP {resp.status_code}): {resp.text}"
        )

    post_id = resp.headers.get("x-restli-id", "created")
    print(f"[ok] Published to LinkedIn ({post_id}) for {post['url']}")


def publish_to_webhook(post: dict, commentary: str, webhook_url: str) -> None:
    """Send post payload to a Zapier/Make/n8n webhook for LinkedIn publishing."""
    payload = {
        "title": post["title"],
        "subtitle": post["subtitle"],
        "summary": post["summary"],
        "commentary": commentary,
        "url": post["url"],
        "image_url": post["cover_url"],
        "tags": post["tags"],
    }
    resp = requests.post(
        webhook_url,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
        json=payload,
        timeout=20,
    )
    resp.raise_for_status()
    print(f"[ok] Sent LinkedIn post payload to webhook (HTTP {resp.status_code})")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Share a Hugo blog post to LinkedIn.")
    parser.add_argument(
        "--post-dir",
        type=Path,
        default=None,
        help="Path to the specific Hugo post bundle folder (defaults to latest YYYY-MM-DD-* post).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Path to the Hugo repository root.",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.environ.get("SITE_BASE_URL", DEFAULT_SITE_URL),
        help="Public site base URL.",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=180,
        help="Max seconds to wait for the live site URL to return HTTP 200.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and print the LinkedIn commentary without calling LinkedIn or waiting.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    posts_dir = args.repo_root.resolve() / "content" / "post"
    post_dir = args.post_dir.resolve() if args.post_dir else find_latest_post_dir(posts_dir)

    if not post_dir or not (post_dir / "index.md").is_file():
        print("[warn] No generated post directory found to share on LinkedIn.")
        return 0

    post = parse_post_bundle(post_dir=post_dir, base_url=args.base_url)
    commentary = build_commentary(post)

    if args.dry_run:
        print(f"[dry-run] URL: {post['url']}")
        print(f"[dry-run] Cover: {post['cover_path']}")
        print("--- LinkedIn Commentary ---")
        print(commentary)
        return 0

    access_token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
    webhook_url = os.environ.get("LINKEDIN_WEBHOOK_URL", "").strip()

    if not access_token and not webhook_url:
        print(
            "[info] LinkedIn sharing skipped: neither LINKEDIN_ACCESS_TOKEN nor "
            "LINKEDIN_WEBHOOK_URL secret is configured."
        )
        return 0

    if args.wait_seconds > 0:
        wait_for_live_url(post["url"], timeout_seconds=args.wait_seconds)

    if access_token:
        publish_to_linkedin_api(post=post, commentary=commentary, access_token=access_token)
    elif webhook_url:
        publish_to_webhook(post=post, commentary=commentary, webhook_url=webhook_url)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
