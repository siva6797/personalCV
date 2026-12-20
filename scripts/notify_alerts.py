#!/usr/bin/env python3
"""Optional instant failure/status notifier for SecureWithSiva automations.

Reads environment secrets gracefully without failing the pipeline if unset:
- ALERT_WEBHOOK_URL: Slack, Discord, Microsoft Teams, or generic JSON webhook URL
- TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID: Optional Telegram Bot notification
"""

from __future__ import annotations

import os
import sys

import requests


def send_notification(title: str, lines: list[str]) -> bool:
    """Dispatch a concise status/completion/failure notification to configured channels."""
    webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not webhook_url and not (tg_token and tg_chat):
        return False

    body_text = f"[{title}]\n" + "\n".join(f"- {ln}" for ln in lines[:12])
    sent = False

    if webhook_url:
        lower = webhook_url.lower()
        if "discord.com/api/webhooks" in lower or "discordapp.com/api/webhooks" in lower:
            payload = {"content": body_text[:1900]}
        else:
            # Compatible with Slack incoming webhooks & generic JSON receivers
            payload = {"text": body_text[:3500], "title": title, "lines": lines[:12]}
        try:
            resp = requests.post(webhook_url, json=payload, timeout=15)
            if 200 <= resp.status_code < 300:
                sent = True
                print("[ok] Dispatched notification to ALERT_WEBHOOK_URL.")
            else:
                print(f"[warn] Alert webhook returned HTTP {resp.status_code}", file=sys.stderr)
        except Exception as exc:
            print(f"[warn] Failed to send webhook notification: {exc}", file=sys.stderr)

    if tg_token and tg_chat:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": body_text[:4000], "disable_web_page_preview": True},
                timeout=15,
            )
            if 200 <= resp.status_code < 300:
                sent = True
                print("[ok] Dispatched alert notification to Telegram.")
            else:
                try:
                    desc = (resp.json() or {}).get("description", "")
                except Exception:
                    desc = ""
                detail = f" ({desc})" if desc else ""
                print(f"[warn] Telegram alert returned HTTP {resp.status_code}{detail}", file=sys.stderr)
        except Exception as exc:
            print(f"[warn] Failed to send Telegram alert: {exc}", file=sys.stderr)

    return sent


def send_failure_alert(title: str, lines: list[str]) -> bool:
    """Backward-compatible alias for failure notifications."""
    return send_notification(title, lines)
