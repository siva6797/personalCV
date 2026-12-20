#!/usr/bin/env python3
"""Distribute newly published SecureWithSiva blog posts to LinkedIn, X, and WhatsApp.

Supports official APIs and webhook bridges independently per platform:
- LinkedIn: LINKEDIN_ACCESS_TOKEN (official REST API) or LINKEDIN_WEBHOOK_URL
- X: X_API_KEY / X_API_SECRET / X_ACCESS_TOKEN / X_ACCESS_TOKEN_SECRET (API v2) or X_WEBHOOK_URL
- WhatsApp:
    1. WHATSAPP_GATEWAY_URL (+ WHATSAPP_GATEWAY_TOKEN, WHATSAPP_TARGET_JID) for Channels/Communities
    2. WHATSAPP_CLOUD_TOKEN + WHATSAPP_PHONE_NUMBER_ID + WHATSAPP_RECIPIENT (official Meta Cloud API)
    3. WHATSAPP_WEBHOOK_URL (Zapier / Make / n8n webhook)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import textwrap
from pathlib import Path

import requests
from requests_oauthlib import OAuth1Session

from share_to_linkedin import (
    DEFAULT_SITE_URL,
    USER_AGENT,
    build_commentary as build_linkedin_text,
    find_latest_post_dir,
    parse_post_bundle,
    publish_to_linkedin_api,
    publish_to_webhook,
    wait_for_live_url,
)


def build_x_text(post: dict) -> str:
    """Build a punchy <=280-char X post (URL counts as 23 chars via t.co)."""
    url = post["url"]
    tags = []
    for tag in post["tags"]:
        alnum = re.sub(r"[^A-Za-z0-9]", "", tag)
        if alnum:
            tags.append(f"#{alnum}")
    hashtag_str = " ".join((tags or ["#CyberSecurity", "#InfoSec"])[:3])

    # Reserve 23 chars for t.co URL + newlines + hashtags
    reserved = 23 + len(hashtag_str) + 6
    max_body = max(80, 275 - reserved)

    title = post["title"].strip()
    subtitle = re.sub(r"\s+", " ", post["subtitle"] or "").strip()
    hook = f"{title} — {subtitle}" if subtitle and len(title) + len(subtitle) + 3 <= max_body else title
    if len(hook) > max_body:
        hook = hook[: max_body - 1].rstrip() + "…"

    return f"{hook}\n\n{url}\n\n{hashtag_str}"


def build_whatsapp_text(post: dict) -> str:
    """Build a WhatsApp-formatted broadcast (<=1000 chars) keeping the full URL intact."""
    footer = f"Read full post & code examples:\n{post['url']}"
    max_body = max(200, 1000 - len(footer) - 2)

    lines = [f"*{post['title']}*"]
    if post["subtitle"]:
        lines.append(f"_{post['subtitle']}_")

    summary = re.sub(r"\*\*(.*?)\*\*", r"\1", post["summary"] or "").strip()
    if summary:
        lines.append(summary)

    if post["takeaways"]:
        bullets = "\n".join(f"• {item}" for item in post["takeaways"][:3])
        candidate = "\n\n".join([*lines, f"*Key Takeaways:*\n{bullets}"])
        if len(candidate) <= max_body:
            lines.append(f"*Key Takeaways:*\n{bullets}")
        else:
            # Fit up to 2 shorter takeaways if 3 overflow the caption budget
            short_bullets = "\n".join(
                f"• {textwrap.shorten(item, width=110, placeholder='…')}"
                for item in post["takeaways"][:2]
            )
            if len("\n\n".join([*lines, f"*Key Takeaways:*\n{short_bullets}"])) <= max_body:
                lines.append(f"*Key Takeaways:*\n{short_bullets}")

    body = "\n\n".join(lines)
    if len(body) > max_body:
        body = body[: max_body - 1].rstrip() + "…"

    return f"{body}\n\n{footer}"


def share_linkedin(post: dict) -> str:
    """Publish to LinkedIn via official REST API or webhook. Returns status label."""
    token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
    webhook = os.environ.get("LINKEDIN_WEBHOOK_URL", "").strip()
    if not token and not webhook:
        return "skipped (no LINKEDIN_ACCESS_TOKEN or LINKEDIN_WEBHOOK_URL)"

    commentary = build_linkedin_text(post)
    if token:
        publish_to_linkedin_api(post=post, commentary=commentary, access_token=token)
    else:
        publish_to_webhook(post=post, commentary=commentary, webhook_url=webhook)
    return "ok"


def share_x(post: dict) -> str:
    """Publish to X via API v2 (+ v1.1 media upload) or webhook. Returns status label."""
    api_key = os.environ.get("X_API_KEY", "").strip()
    api_secret = os.environ.get("X_API_SECRET", "").strip()
    access_token = os.environ.get("X_ACCESS_TOKEN", "").strip()
    access_secret = os.environ.get("X_ACCESS_TOKEN_SECRET", "").strip()
    webhook = os.environ.get("X_WEBHOOK_URL", "").strip()

    has_oauth = all([api_key, api_secret, access_token, access_secret])
    if not has_oauth and not webhook:
        return "skipped (no X API credentials or X_WEBHOOK_URL)"

    tweet_text = build_x_text(post)

    if has_oauth:
        oauth = OAuth1Session(
            api_key,
            client_secret=api_secret,
            resource_owner_key=access_token,
            resource_owner_secret=access_secret,
        )
        media_id = None
        if post["cover_path"] is not None:
            with open(post["cover_path"], "rb") as fh:
                media_resp = oauth.post(
                    "https://upload.twitter.com/1.1/media/upload.json",
                    files={"media": fh},
                    timeout=30,
                )
            if media_resp.status_code in (200, 201):
                media_id = (media_resp.json() or {}).get("media_id_string")
            else:
                print(
                    f"[warn] X media upload failed ({media_resp.status_code}): {media_resp.text}",
                    file=sys.stderr,
                )

        payload: dict = {"text": tweet_text}
        if media_id:
            payload["media"] = {"media_ids": [media_id]}

        tweet_resp = oauth.post("https://api.x.com/2/tweets", json=payload, timeout=20)
        if tweet_resp.status_code not in (200, 201):
            raise RuntimeError(f"X API v2 failed ({tweet_resp.status_code}): {tweet_resp.text}")
        tweet_id = ((tweet_resp.json() or {}).get("data") or {}).get("id", "created")
        print(f"[ok] Published to X (id={tweet_id})")
        return "ok"

    resp = requests.post(
        webhook,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
        json={
            "title": post["title"],
            "text": tweet_text,
            "url": post["url"],
            "image_url": post["cover_url"],
            "tags": post["tags"],
        },
        timeout=20,
    )
    resp.raise_for_status()
    print(f"[ok] Sent X post payload to webhook (HTTP {resp.status_code})")
    return "ok"


def share_whatsapp(post: dict) -> str:
    """Publish to WhatsApp Channel/Community gateway, Meta Cloud API, or webhook."""
    gw_url = os.environ.get("WHATSAPP_GATEWAY_URL", "").strip()
    gw_token = os.environ.get("WHATSAPP_GATEWAY_TOKEN", "").strip()
    target_jid = os.environ.get("WHATSAPP_TARGET_JID", "").strip()
    gw_type = os.environ.get("WHATSAPP_GATEWAY_TYPE", "whapi").strip().lower()

    cloud_token = os.environ.get("WHATSAPP_CLOUD_TOKEN", "").strip()
    phone_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    recipient = os.environ.get("WHATSAPP_RECIPIENT", "").strip()
    api_ver = os.environ.get("WHATSAPP_API_VERSION", "v21.0").strip()

    webhook = os.environ.get("WHATSAPP_WEBHOOK_URL", "").strip()

    message = build_whatsapp_text(post)

    # 1. Channel / Community Gateway (e.g., Whapi.Cloud or WAHA)
    if gw_url and target_jid:
        headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
        if gw_token:
            headers["Authorization"] = f"Bearer {gw_token}"

        if gw_type == "waha":
            endpoint = f"{gw_url.rstrip('/')}/api/sendImage" if post["cover_url"] else f"{gw_url.rstrip('/')}/api/sendText"
            payload = (
                {"chatId": target_jid, "file": {"url": post["cover_url"]}, "caption": message}
                if post["cover_url"]
                else {"chatId": target_jid, "text": message}
            )
            if gw_token:
                headers["X-Api-Key"] = gw_token
        else:  # Default Whapi.Cloud-compatible REST format
            endpoint = gw_url if "/messages/" in gw_url else (
                f"{gw_url.rstrip('/')}/messages/image" if post["cover_url"] else f"{gw_url.rstrip('/')}/messages/text"
            )
            payload = (
                {"to": target_jid, "media": post["cover_url"], "caption": message}
                if post["cover_url"]
                else {"to": target_jid, "body": message}
            )

        resp = requests.post(endpoint, headers=headers, json=payload, timeout=25)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"WhatsApp gateway failed ({resp.status_code}): {resp.text}")
        print(f"[ok] Published to WhatsApp target {target_jid}")
        return "ok"

    # 2. Official Meta WhatsApp Cloud API (1:1 delivery to admin phone for 1-tap Channel forward)
    if cloud_token and phone_id and recipient:
        endpoint = f"https://graph.facebook.com/{api_ver}/{phone_id}/messages"
        headers = {
            "Authorization": f"Bearer {cloud_token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        if post["cover_url"]:
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "image",
                "image": {"link": post["cover_url"], "caption": message},
            }
        else:
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "text",
                "text": {"preview_url": True, "body": message},
            }
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=20)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"WhatsApp Cloud API failed ({resp.status_code}): {resp.text}")
        print(f"[ok] Sent WhatsApp Cloud message to {recipient}")
        return "ok"

    # 3. Generic Webhook (Zapier / Make / n8n)
    if webhook:
        resp = requests.post(
            webhook,
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
            json={
                "title": post["title"],
                "subtitle": post["subtitle"],
                "summary": post["summary"],
                "message": message,
                "url": post["url"],
                "image_url": post["cover_url"],
                "tags": post["tags"],
                "target": target_jid,
            },
            timeout=20,
        )
        resp.raise_for_status()
        print(f"[ok] Sent WhatsApp post payload to webhook (HTTP {resp.status_code})")
        return "ok"

    return "skipped (no WHATSAPP_GATEWAY_URL, WHATSAPP_CLOUD_TOKEN, or WHATSAPP_WEBHOOK_URL)"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Distribute a Hugo post to LinkedIn, X, and WhatsApp.")
    parser.add_argument("--post-dir", type=Path, default=None, help="Path to post bundle directory.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--base-url", type=str, default=os.environ.get("SITE_BASE_URL", DEFAULT_SITE_URL))
    parser.add_argument("--platforms", type=str, default="all", help="Comma-separated: linkedin,x,whatsapp or all.")
    parser.add_argument("--wait-seconds", type=int, default=180)
    parser.add_argument("--force-share", action="store_true", help="Share even if already recorded in social_ledger.json.")
    parser.add_argument("--dry-run", action="store_true", help="Print formatted messages without posting.")
    return parser.parse_args()


def load_ledger(ledger_path: Path) -> dict:
    """Load persisted distribution ledger mapping post folder -> platform timestamps."""
    if not ledger_path.is_file():
        return {}
    try:
        data = json.loads(ledger_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_ledger(ledger_path: Path, ledger: dict) -> None:
    """Persist distribution ledger cleanly sorted."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()
    repo_root = args.repo_root.resolve()
    posts_dir = repo_root / "content" / "post"
    post_dir = args.post_dir.resolve() if args.post_dir else find_latest_post_dir(posts_dir)

    if not post_dir or not (post_dir / "index.md").is_file():
        print("[warn] No generated post directory found to distribute.")
        return 0

    post = parse_post_bundle(post_dir=post_dir, base_url=args.base_url)

    raw_platforms = (args.platforms or "all").strip().lower()
    if raw_platforms == "all":
        selected = ["linkedin", "x", "whatsapp"]
    else:
        selected = [p.strip() for p in raw_platforms.split(",") if p.strip()]

    if args.dry_run:
        print(f"[dry-run] Post URL: {post['url']}")
        print(f"[dry-run] Cover URL: {post['cover_url']}")
        if "linkedin" in selected:
            print("\n=== LINKEDIN ===\n" + build_linkedin_text(post))
        if "x" in selected:
            print("\n=== X (TWITTER) ===\n" + build_x_text(post))
        if "whatsapp" in selected:
            print("\n=== WHATSAPP ===\n" + build_whatsapp_text(post))
        return 0

    ledger_path = repo_root / "data" / "social_ledger.json"
    ledger = load_ledger(ledger_path)
    slug_key = post_dir.name
    existing_entry = ledger.get(slug_key, {})

    pending = [
        name for name in selected
        if args.force_share or not existing_entry.get(name)
    ]
    if not pending:
        print(f"[info] {slug_key} already distributed for {selected}; skipping (use --force-share to resend).")
        return 0

    if args.wait_seconds > 0:
        wait_for_live_url(post["url"], timeout_seconds=args.wait_seconds)

    handlers = {
        "linkedin": share_linkedin,
        "x": share_x,
        "whatsapp": share_whatsapp,
    }
    failures = 0
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updated_ledger = False

    for name in pending:
        fn = handlers.get(name)
        if not fn:
            print(f"[warn] Unknown platform '{name}'; skipping.", file=sys.stderr)
            continue
        try:
            status = fn(post)
            print(f"[{name}] {status}")
            if status == "ok":
                ledger.setdefault(slug_key, {})[name] = now_iso
                updated_ledger = True
        except Exception as exc:
            failures += 1
            print(f"[error] [{name}] distribution failed: {exc}", file=sys.stderr)

    if updated_ledger:
        save_ledger(ledger_path, ledger)
        print(f"[ok] Updated social ledger: {ledger_path}")

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
