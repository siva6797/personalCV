#!/usr/bin/env python3
"""AI-Powered Daily LinkedIn Cybersecurity Research, QA, Publishing & Dashboard Engine."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Optional

import requests
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from generate_daily_post import (
    DEFAULT_TEXT_MODELS,
    DiagramNode,
    VisualDiagram,
    _discover_text_models,
    _is_not_found_error,
    _is_transient_api_error,
    _unique_models,
)
from linkedin_db import (
    CATEGORIES,
    IST,
    compute_recommended_schedule,
    default_analytics,
    extract_cves,
    import_analytics_csv,
    load_json,
    make_topic_id,
    now_ist,
    now_ist_iso,
    save_json,
    seed_baseline_database,
    tokenize_keywords,
)
from linkedin_qa import (
    CATEGORY_BADGES,
    CATEGORY_DEFAULT_HASHTAGS,
    LinkedInPostDraft,
    ReferenceItem,
    clean_word_fit,
    evaluate_post_qa,
    format_linkedin_body,
    render_linkedin_visual,
)
from linkedin_research import collect_category_research
from notify_alerts import send_failure_alert, send_notification
from share_to_linkedin import (
    DEFAULT_LINKEDIN_VERSION,
    DEFAULT_SITE_URL,
    USER_AGENT,
    resolve_linkedin_author,
    upload_linkedin_image,
    wait_for_live_url,
)

CATEGORY_INSTRUCTIONS = {
    "trending_cyber_tech": (
        "POST 1 — TRENDING CYBERSECURITY & CYBER TECHNOLOGY:\n"
        "Select the most impactful breaking/viral cybersecurity or cloud/DevSecOps/Zero-Trust/AI-security "
        "development (prioritize breaking_72h items corroborated by multiple sources). Explain why it matters "
        "to CISOs, engineers, and security leaders, real-world implications, and concrete defensive takeaways."
    ),
    "vulnerabilities_cve_research": (
        "POST 2 — RECENT VULNERABILITIES, CVEs & SECURITY RESEARCH:\n"
        "Select a newly disclosed or actively exploited CVE / advisory (from CISA KEV, NIST NVD, Unit 42, "
        "CrowdStrike, SANS ISC, or security news). Include exact CVE ID(s) ONLY from the verified candidates. "
        "Cover: (1) what the vulnerability is, (2) affected products/technologies, (3) severity & business impact, "
        "(4) whether exploitation in the wild is reported (state honestly), (5) remediation steps, and (6) official references."
    ),
    "tools_ai_kali": (
        "POST 3 — EMERGING CYBERSECURITY TOOLS, AI & KALI LINUX:\n"
        "Select a genuinely new, recently updated, or trending cybersecurity/AI-security/pentesting/Kali Linux tool "
        "from the candidates (prefer GitHub security repos, Kali Linux releases, or new AI defense tools). "
        "Cover: (1) what it does, (2) key capabilities, (3) how it differs from existing tools, "
        "(4) practical engineering/SOC/pentest use cases, (5) brief install/config guidance, and (6) responsible authorized use. "
        "Set visual_diagram.diagram_layout = 'tool_blueprint'."
    ),
}


def _build_post_prompt(
    category_key: str,
    slot: int,
    recommended_hhmm: str,
    candidates: list[dict],
    covered_titles: list[str],
    revision_feedback: list[str] | None = None,
) -> str:
    cand_lines = []
    for idx, c in enumerate(candidates[:18], start=1):
        extra = ""
        if c.get("cves"):
            extra += f" | CVEs: {', '.join(c['cves'])}"
        if c.get("cvss_score"):
            extra += f" | CVSS: {c['cvss_score']} ({c.get('severity', '')})"
        if c.get("exploited_in_wild"):
            extra += " | Exploited-In-Wild: Yes (CISA KEV)"
        if c.get("corroborated_urls"):
            extra += f" | Corroborated By: {'; '.join(c['corroborated_urls'])}"
        cand_lines.append(
            f"[{idx}] Source: {c['source']} | Date: {c.get('published_date', 'recent')} | Freshness: {c['freshness']}{extra}\n"
            f"    Title: {c['title']}\n"
            f"    URL: {c['url']}\n"
            f"    Summary: {c['summary']}"
        )

    candidates_block = "\n\n".join(cand_lines) if cand_lines else "(No live feed candidates available.)"
    history_block = "\n".join(f"- {t}" for t in covered_titles[-60:]) or "- (none)"
    revision_block = ""
    if revision_feedback:
        revision_block = (
            "\nMANDATORY REVISION FEEDBACK FROM PREVIOUS QA ATTEMPT (FIX ALL OF THESE):\n"
            + "\n".join(f"- {item}" for item in revision_feedback)
            + "\n"
        )

    hashtag_guidance = {
        "trending_cyber_tech": "#CyberSecurity #InfoSec #CloudSecurity #DevSecOps #ZeroTrust (swap 1-2 for exact sub-domain like #AISecurity or #IdentitySecurity)",
        "vulnerabilities_cve_research": "#CyberSecurity #VulnerabilityManagement #ThreatIntel #AppSec #IncidentResponse (include #CVE2026... tag without hyphens when a verified CVE applies)",
        "tools_ai_kali": "#CyberSecurity #AISecurity #EthicalHacking #KaliLinux #PenTesting (or swap 1 for #OpenSourceSecurity / #SecOps)",
    }.get(category_key, "#CyberSecurity #InfoSec #CloudSecurity #DevSecOps #ThreatIntel")

    return f"""You are an expert Cybersecurity Content Strategist and LinkedIn Technical Writer optimizing reach across a 15,000+ cybersecurity network.

{CATEGORY_INSTRUCTIONS[category_key]}
{revision_block}
TOPICS ALREADY COVERED (DO NOT REPEAT OR OVERLAP):
{history_block}

VERIFIED LIVE RESEARCH CANDIDATES:
{candidates_block}

STRICT WRITING & ACCURACY RULES:
1. NEVER invent CVE IDs, CVSS scores, affected versions, exploitation claims, or URLs. Use ONLY facts present in the verified candidates above.
2. Write in a natural, authoritative, human-written LinkedIn voice. Avoid generic AI openers ("In today's digital landscape", "Delve into", "Buckle up", "Game-changer").
3. Win LinkedIn's 'See more' fold: keep `opening_hook` punchy and under 200 characters (1-2 sharp sentences with real operational stakes).
4. Structure clearly: short paragraphs (1-3 lines), scannable `•` bullets, zero outbound URL clutter inside the main prose, and explicitly guide readers to look at/save the attached diagram in `practical_recommendations`.
5. End with an engaging 1-sentence engineering discussion question ending in `?`.
6. Output **5 focused hashtags** following this category mix: {hashtag_guidance}. Cite 1 to 3 exact verified source URLs in `references`.
7. Recommend IST time `{recommended_hhmm}`.
8. Populate `visual_diagram` so the `1200x627` diagram visually explains THIS exact topic:
   - Choose `diagram_layout` cleanly for feed variety (`dual_reality` for risk-vs-hardening comparisons, `blast_radius` or `stack_xray` for 2x2 vulnerability/blast-radius grids, `kill_chain` for sequential attacks, `tool_blueprint` for Post 3). Preferred layout hint for Slot {slot} today: `{"tool_blueprint" if slot == 3 else ("dual_reality" if slot == 1 else "blast_radius")}`.
   - Provide 4 concise, accurately spelled `nodes`, 3 crisp `edge_labels` (max 9 chars each), `defense_banner`, and 3 `defense_steps`.
"""


def _generate_draft_with_gemini(
    client: genai.Client,
    text_model: str,
    prompt: str,
    max_retries: int = 3,
) -> LinkedInPostDraft:
    candidates = _unique_models(text_model, DEFAULT_TEXT_MODELS)
    tried: set[str] = set()
    last_exc: Optional[Exception] = None

    for round_idx in range(2):
        for model_name in candidates:
            if model_name in tried:
                continue
            tried.add(model_name)
            for attempt in range(1, max_retries + 1):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=LinkedInPostDraft,
                            temperature=0.5,
                        ),
                    )
                    if resp.parsed is not None:
                        return resp.parsed
                    return LinkedInPostDraft.model_validate_json(resp.text)
                except (genai_errors.APIError, ValidationError, ValueError) as exc:
                    last_exc = exc
                    if isinstance(exc, genai_errors.APIError) and _is_not_found_error(exc):
                        break
                    if isinstance(exc, (ValidationError, ValueError)) or _is_transient_api_error(exc):
                        if attempt < max_retries:
                            wait_s = (5 if attempt == 1 else 15) + random.uniform(0, 2.5)
                            print(f"[warn] Retrying {model_name} in {wait_s:.1f}s ({exc})", file=sys.stderr)
                            time.sleep(wait_s)
                            continue
                        break
                    raise
        if round_idx == 0:
            candidates = _discover_text_models(client)
    if last_exc:
        raise last_exc
    raise RuntimeError("No Gemini model succeeded.")


def run_research_and_generate(
    repo_root: Path,
    base_url: str,
    dry_run: bool = False,
    force_today: bool = False,
) -> int:
    """Research today's 3 categories, generate, run 5-level QA (with revisions), and schedule."""
    db_path = repo_root / "data" / "linkedin_content_db.json"
    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    db = seed_baseline_database(repo_root)
    analytics, imported_metrics = import_analytics_csv(repo_root)
    if imported_metrics:
        print(f"[info] Imported {imported_metrics} new LinkedIn analytics rows and refined schedule.")
    if not analytics:
        analytics = load_json(analytics_path, default_analytics())

    today_ist = now_ist().date()
    today_str = today_ist.isoformat()
    slots_map = compute_recommended_schedule(today_ist, analytics)

    existing_today_slots = {
        int(p.get("slot", 0))
        for p in db.get("posts", [])
        if p.get("research_date") == today_str and p.get("slot") in (1, 2, 3)
    }
    if not force_today and existing_today_slots == {1, 2, 3}:
        print(f"[info] All 3 LinkedIn posts for {today_str} already exist; skipping generation.")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key and not dry_run:
        print("[error] GEMINI_API_KEY is required for research-and-generate.", file=sys.stderr)
        return 1

    text_model = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
    client = genai.Client(api_key=api_key) if api_key else None

    print("[info] Conducting multi-source cybersecurity research...")
    research_pools = collect_category_research(db)
    for cat_key, items in research_pools.items():
        print(f"[info]   {cat_key}: {len(items)} deduplicated candidates")

    assets_dir = (
        repo_root / "reports" / "sample_preview" / today_str
        if dry_run
        else repo_root / "static" / "linkedin-assets" / today_str
    )
    assets_dir.mkdir(parents=True, exist_ok=True)

    for slot in (1, 2, 3):
        if not force_today and slot in existing_today_slots:
            print(f"[info] Slot {slot} already prepared for {today_str}; skipping.")
            continue

        cat_info = CATEGORIES[slot]
        cat_key = cat_info["key"]
        candidates = research_pools.get(cat_key, [])
        covered_titles = [p.get("title", "") for p in db.get("posts", [])]
        rec_hhmm = slots_map[slot][11:16]
        img_rel = f"linkedin-assets/{today_str}/post-{slot}.png"
        img_abs = assets_dir / f"post-{slot}.png"
        img_url = f"{base_url.rstrip('/')}/{img_rel}"

        audit_log = [f"{now_ist_iso()} | Research Completed ({len(candidates)} verified candidates)"]

        if client is None:
            # Offline/no-key sample dry-run draft grounded in real candidate facts (no placeholder text)
            top = candidates[0] if candidates else {
                "source": "Advisories",
                "title": f"{cat_info['label']} Briefing",
                "url": f"{base_url}/",
                "published_date": today_str,
                "cves": [],
                "summary": "Live cybersecurity intelligence feed sample.",
            }
            raw_title = re.sub(r"\s*The post .* appeared first on .*", "", top["title"]).strip()
            raw_summary = re.sub(r"\s*The post .* appeared first on .*", "", top.get("summary", "")).strip()
            clean_title = clean_word_fit(raw_title, 100)
            cves_found = top.get("cves", [])
            cve_tag = ", ".join(cves_found[:2]) if cves_found else top.get("source", "Advisory")

            if slot == 3:
                tool_label = clean_word_fit(top.get("tool_name") or raw_title.split(":")[0], 18)
                nodes = [
                    DiagramNode(label="Target Scope", sublabel=clean_word_fit(f"{tool_label} authorization & scope.", 44), icon="globe", role="threat"),
                    DiagramNode(label=clean_word_fit(tool_label, 18), sublabel=clean_word_fit(raw_summary or "Automated security workflow.", 44), icon="code", role="target"),
                    DiagramNode(label="Audit Output", sublabel="Evidence-backed security checks.", icon="database", role="impact"),
                    DiagramNode(label="Human Review", sublabel="Validate in staging before prod.", icon="shield", role="defense"),
                ]
                edges = ["scopes", "runs", "reviews"]
                banner = clean_word_fit(f"Test {tool_label} only on authorized environments and verify findings manually.", 90)
                steps = ["Verify Repository", "Authorized Sandbox", "Peer Review Output"]
                hook = f"Practitioners evaluating {tool_label} need clear guardrails alongside automation speed."
                rec = f"Review documentation for {tool_label}, pin release hashes, and restrict execution to approved targets."
            elif slot == 2:
                nodes = [
                    DiagramNode(label=clean_word_fit(cve_tag, 18), sublabel=clean_word_fit(f"Reported by {top.get('source', 'Advisory')}.", 44), icon="attacker", role="threat"),
                    DiagramNode(label="Affected System", sublabel=clean_word_fit(raw_title, 44), icon="server", role="target"),
                    DiagramNode(label="Exploit Exposure", sublabel=clean_word_fit(raw_summary, 44), icon="key", role="impact"),
                    DiagramNode(label="Vendor Patch", sublabel="Apply advisory fixes & IOC hunt.", icon="shield", role="defense"),
                ]
                edges = ["targets", "impacts", "patches"]
                banner = clean_word_fit(f"Check asset inventory for {cve_tag} exposure and validate vendor remediation steps.", 90)
                steps = ["Inventory Versions", "Deploy Vendor Patch", "Hunt Active IOCs"]
                hook = f"{cve_tag} highlights why rapid exposure verification outperforms generic perimeter alerting."
                rec = f"Inventory exposed assets tied to {cve_tag}, apply official vendor patches, and confirm exploit telemetry."
            else:
                nodes = [
                    DiagramNode(label=clean_word_fit(top.get("source", "Threat Feed"), 18), sublabel=clean_word_fit(f"Published {top.get('published_date', today_str)}.", 44), icon="globe", role="threat"),
                    DiagramNode(label="Control Plane", sublabel=clean_word_fit(raw_title, 44), icon="cloud", role="target"),
                    DiagramNode(label="Operational Risk", sublabel=clean_word_fit(raw_summary, 44), icon="database", role="impact"),
                    DiagramNode(label="Zero Trust Fix", sublabel="Harden tokens, RBAC & logs.", icon="shield", role="defense"),
                ]
                edges = ["probes", "risks", "hardens"]
                banner = clean_word_fit(f"Align cloud, backup, and identity hardening directly with {top.get('source', 'this advisory')}.", 90)
                steps = ["Audit Exposure", "Harden Privileges", "Verify Telemetry"]
                hook = f"{clean_title} shows how operational plugins and trust boundaries stay top attacker targets."
                rec = "Review exposed management interfaces, rotate high-privilege credentials, and enforce least privilege."

            ref_items = [ReferenceItem(title=clean_word_fit(raw_title, 80), url=top["url"], published_date=top.get("published_date", today_str))]
            for extra_url in top.get("corroborating_urls", [])[:2]:
                if extra_url and extra_url != top["url"]:
                    ref_items.append(ReferenceItem(title="Corroborating Coverage", url=extra_url, published_date=top.get("published_date", today_str)))

            cat_tags = list(CATEGORY_DEFAULT_HASHTAGS.get(cat_key, ["#CyberSecurity", "#InfoSec", "#CloudSecurity", "#DevSecOps", "#ThreatIntel"]))
            if slot == 2 and cves_found:
                cat_tags = [re.sub(r"[^A-Za-z0-9#]", "", cves_found[0])] + cat_tags[:4]

            offline_layout = "tool_blueprint" if slot == 3 else ("dual_reality" if slot == 1 else "blast_radius")
            draft = LinkedInPostDraft(
                headline=clean_title,
                opening_hook=clean_word_fit(hook, 195),
                main_content=(
                    f"{raw_summary}\n\n"
                    f"• Primary Source: {top['source']} ({top.get('published_date', today_str)})\n"
                    f"• Key Focus: {clean_title}\n"
                    "• Engineering Check: Confirm affected versions, privileges, and detection rules in your stack."
                ),
                practical_recommendations=f"{rec} Save the architecture visual below for your team's triage checklist.",
                closing_question="Where did your team see the fastest detection gap closure this quarter?",
                hashtags=cat_tags,
                references=ref_items,
                visual_concept=f"Topic-aligned technical diagram for {clean_word_fit(raw_title, 54)}",
                recommended_ist_time=rec_hhmm,
                cve_ids=cves_found,
                tool_names=[top["tool_name"]] if top.get("tool_name") else [],
                keywords=sorted(tokenize_keywords(raw_title))[:8],
                visual_diagram=VisualDiagram(
                    diagram_layout=offline_layout,
                    affected_layer=CATEGORY_BADGES.get(cat_key, "CYBERSECURITY"),
                    diagram_title=clean_word_fit(raw_title, 54),
                    theme_accent="cyan" if slot == 1 else ("crimson" if slot == 2 else "emerald"),
                    nodes=nodes,
                    edge_labels=edges,
                    defense_banner=banner,
                    defense_steps=steps,
                ),
            )
            render_linkedin_visual(cat_key, draft, img_abs)
            qa_result = evaluate_post_qa(cat_key, draft, img_abs, candidates, db, client=None)
            audit_log.append(f"{now_ist_iso()} | Offline Sample Draft & Visual Generated (awaiting GEMINI_API_KEY for AI QA)")
        else:
            revision_notes: list[str] | None = None
            draft = None
            qa_result = None
            for rev_attempt in range(1, 4):
                prompt = _build_post_prompt(
                    category_key=cat_key,
                    slot=slot,
                    recommended_hhmm=rec_hhmm,
                    candidates=candidates,
                    covered_titles=covered_titles,
                    revision_feedback=revision_notes,
                )
                draft = _generate_draft_with_gemini(client, text_model, prompt)
                audit_log.append(f"{now_ist_iso()} | Content Generated (attempt {rev_attempt})")
                render_linkedin_visual(cat_key, draft, img_abs)
                audit_log.append(f"{now_ist_iso()} | Image Generated ({img_rel})")
                qa_result = evaluate_post_qa(
                    cat_key, draft, img_abs, candidates, db, client=client, text_model=text_model
                )
                audit_log.append(
                    f"{now_ist_iso()} | QA Review attempt {rev_attempt}: "
                    f"score={qa_result['total_score']}/100 approved={qa_result['approved']}"
                )
                if qa_result["approved"]:
                    break
                revision_notes = qa_result["blocking_reasons"] + qa_result["warnings"]
                print(
                    f"[warn] Slot {slot} scored {qa_result['total_score']}/100; revising ({revision_notes[:2]})...",
                    file=sys.stderr,
                )

        assert draft is not None and qa_result is not None
        if qa_result["approved"]:
            final_status = "Scheduled"
            audit_log.append(f"{now_ist_iso()} | Approved & Scheduled for {slots_map[slot]}")
        elif not qa_result.get("ai_qa_executed") and not qa_result["blocking_reasons"]:
            final_status = "Quality Review Pending"
            audit_log.append(f"{now_ist_iso()} | Quality Review Pending (GEMINI_API_KEY required for AI QA)")
        else:
            final_status = "Revision Required"
            audit_log.append(f"{now_ist_iso()} | Blocked at QA: {qa_result['blocking_reasons']}")

        topic_id = make_topic_id(cat_key, draft.headline, today_str)
        cves = sorted(set(draft.cve_ids) | set(extract_cves(draft.headline + " " + draft.main_content)))
        record = {
            "topic_id": topic_id,
            "category": cat_key,
            "category_label": cat_info["label"],
            "slot": slot,
            "headline": draft.headline,
            "title": draft.headline,
            "summary": draft.opening_hook,
            "formatted_post": format_linkedin_body(draft, category_key=cat_key),
            "visual_concept": draft.visual_concept,
            "image_path": str(img_abs.relative_to(repo_root)).replace("\\", "/"),
            "image_url": img_url,
            "cve_ids": cves,
            "tool_names": draft.tool_names,
            "keywords": draft.keywords or sorted(tokenize_keywords(draft.headline))[:8],
            "sources": [r.model_dump() for r in draft.references],
            "scores": qa_result,
            "research_date": today_str,
            "creation_date": now_ist_iso(),
            "scheduled_ist": slots_map[slot],
            "status": final_status,
            "published_at": None,
            "linkedin_post_url": None,
            "publishing_method": None,
            "analytics": {"status": "Performance Tracking Pending"},
            "audit_log": audit_log,
        }
        db["posts"].append(record)
        print(f"[ok] Slot {slot} ({cat_key}): {final_status} | Score {qa_result['total_score']}/100 | {draft.headline}")

    db["last_updated_ist"] = now_ist_iso()
    today_summary = [
        f"Slot {p.get('slot')}: {p.get('status')} | {(p.get('scores') or {}).get('total_score', 0)}/100 | {clean_word_fit(p.get('headline', ''), 70)}"
        for p in sorted(db.get("posts", []), key=lambda x: int(x.get("slot", 9)))
        if p.get("research_date") == today_str and p.get("slot") in (1, 2, 3)
    ]
    if not dry_run:
        save_json(db_path, db)
        blocked_today = [
            f"Slot {p.get('slot')}: {p.get('headline')} ({'; '.join((p.get('scores') or {}).get('blocking_reasons', []))})"
            for p in db.get("posts", [])
            if p.get("research_date") == today_str and p.get("status") == "Revision Required"
        ]
        if blocked_today:
            send_failure_alert(f"LinkedIn Content QA Blocked ({today_str} IST)", blocked_today)
        elif today_summary:
            send_notification(f"LinkedIn Daily Content Ready ({today_str} IST)", today_summary)
    else:
        save_json(repo_root / "reports" / "sample_preview" / "sample_db.json", db)
        if today_summary:
            send_notification(f"LinkedIn Sample Test Completed ({today_str} IST)", today_summary)

    render_dashboard_files(repo_root, db, analytics, dry_run=dry_run)
    return 0


def _publish_single_linkedin(record: dict, repo_root: Path) -> tuple[bool, str, str | None, str]:
    """Publish one approved post to LinkedIn API or Make webhook. Returns (ok, method, post_url, msg)."""
    access_token = os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip()
    webhook_url = (
        os.environ.get("LINKEDIN_ENGINE_WEBHOOK_URL", "").strip()
        or os.environ.get("LINKEDIN_WEBHOOK_URL", "").strip()
    )
    img_abs = repo_root / record["image_path"]
    body = record["formatted_post"]

    if access_token:
        api_ver = os.environ.get("LINKEDIN_API_VERSION", DEFAULT_LINKEDIN_VERSION).strip()
        author_urn = resolve_linkedin_author(access_token)
        image_urn = None
        if img_abs.is_file():
            image_urn = upload_linkedin_image(access_token, author_urn, img_abs, api_ver)

        payload: dict = {
            "author": author_urn,
            "commentary": body,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        if image_urn:
            payload["content"] = {"media": {"title": record["headline"][:200], "id": image_urn}}

        resp = requests.post(
            "https://api.linkedin.com/rest/posts",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Linkedin-Version": api_ver,
                "X-Restli-Protocol-Version": "2.0.0",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            json=payload,
            timeout=25,
        )
        if resp.status_code not in (200, 201):
            return False, "linkedin_api", None, f"HTTP {resp.status_code}: {resp.text}"
        post_urn = resp.headers.get("x-restli-id", "")
        post_url = f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else None
        return True, "linkedin_api", post_url, f"Published via LinkedIn API ({post_urn or 'ok'})"

    if webhook_url:
        # Ensure live image URL is reachable on Netlify before firing Make.com
        if record.get("image_url"):
            wait_for_live_url(record["image_url"], timeout_seconds=120)
        payload = {
            "source_pipeline": "linkedin_content_engine",
            "post_type": "image",
            "image_only": True,
            "topic_id": record["topic_id"],
            "category": record["category_label"],
            "title": record["headline"],
            "headline": record["headline"],
            "subtitle": record.get("visual_concept", ""),
            "summary": record["summary"],
            "commentary": body,
            "url": record["image_url"],
            "image_url": record["image_url"],
            "tags": record.get("keywords", []),
        }
        resp = requests.post(
            webhook_url,
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
            json=payload,
            timeout=20,
        )
        if resp.status_code not in (200, 201, 202):
            return False, "make_webhook", None, f"Webhook HTTP {resp.status_code}: {resp.text}"
        return (
            True,
            "make_webhook",
            None,
            f"Delivered to Make.com webhook (HTTP {resp.status_code}; native LinkedIn post URL unavailable via 1-way webhook)",
        )

    return False, "manual_required", None, "No LINKEDIN_ACCESS_TOKEN or LINKEDIN_WEBHOOK_URL configured; manual publishing required."


def run_publish(repo_root: Path, slot_arg: str, dry_run: bool = False) -> int:
    """Publish due or slot-matched Approved/Scheduled posts with duplicate prevention."""
    db_path = repo_root / "data" / "linkedin_content_db.json"
    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    db = seed_baseline_database(repo_root)
    analytics = load_json(analytics_path, default_analytics())

    current_ist = now_ist()
    today_str = current_ist.date().isoformat()
    failures = 0
    published_lines: list[str] = []

    for record in db.get("posts", []):
        if record.get("research_date") != today_str:
            continue
        if record.get("status") in ("Published Successfully", "Performance Tracking"):
            continue
        if record.get("status") not in ("Approved", "Scheduled", "Publishing Failed"):
            print(f"[skip] Slot {record.get('slot')} status is '{record.get('status')}' (not approved).")
            continue

        slot = int(record.get("slot", 0))
        if slot_arg != "due" and str(slot) != str(slot_arg):
            continue
        if slot_arg == "due":
            try:
                sched_dt = dt.datetime.fromisoformat(record["scheduled_ist"])
                if current_ist < sched_dt:
                    print(f"[info] Slot {slot} scheduled for {record['scheduled_ist']}; not due yet.")
                    continue
            except Exception:
                pass

        if dry_run:
            print(f"[dry-run] Would publish Slot {slot}: {record['headline']}")
            continue

        ok, method, post_url, msg = _publish_single_linkedin(record, repo_root)
        ts = now_ist_iso()
        if ok:
            record["status"] = "Published Successfully"
            record["published_at"] = ts
            record["linkedin_post_url"] = post_url
            record["publishing_method"] = method
            record.setdefault("audit_log", []).append(f"{ts} | {msg}")
            analytics["slot_performance"].setdefault(str(slot), {"posts": 0, "total_impressions": 0, "total_engagements": 0})
            analytics["slot_performance"][str(slot)]["posts"] += 1
            published_lines.append(
                f"Slot {slot}: {clean_word_fit(record['headline'], 65)} ({post_url or method})"
            )
            print(f"[ok] Slot {slot}: {msg}")
        else:
            record["status"] = "Publishing Failed"
            record["publishing_method"] = method
            record.setdefault("audit_log", []).append(f"{ts} | FAILED: {msg}")
            print(f"[error] Slot {slot}: {msg}", file=sys.stderr)
            failures += 1

    if not dry_run:
        db["last_updated_ist"] = now_ist_iso()
        save_json(db_path, db)
        save_json(analytics_path, analytics)
        if failures:
            failed_lines = [
                f"Slot {p.get('slot')}: {p.get('headline')} ({p.get('audit_log', ['failed'])[-1]})"
                for p in db.get("posts", [])
                if p.get("research_date") == today_str and p.get("status") == "Publishing Failed"
            ]
            send_failure_alert("LinkedIn Scheduled Publishing Failed", failed_lines or [f"{failures} slot(s) failed."])
        elif published_lines:
            send_notification(f"LinkedIn Post Published ({today_str} IST)", published_lines)
        elif slot_arg != "due":
            send_notification(f"LinkedIn Publish Check ({today_str} IST)", [f"No approved unposted entries due for slot={slot_arg}."])
    render_dashboard_files(repo_root, db, analytics, dry_run=dry_run)
    return 1 if failures else 0


def run_verify_and_dashboard(repo_root: Path) -> int:
    """Verify today's publication status, detect missed/failed posts, and refresh dashboards."""
    db_path = repo_root / "data" / "linkedin_content_db.json"
    analytics_path = repo_root / "data" / "linkedin_analytics.json"
    db = seed_baseline_database(repo_root)
    analytics, imported_metrics = import_analytics_csv(repo_root)
    if imported_metrics:
        print(f"[info] Imported {imported_metrics} new LinkedIn analytics rows during verify.")
    if not analytics:
        analytics = load_json(analytics_path, default_analytics())

    today_str = now_ist().date().isoformat()
    today_posts = sorted(
        [p for p in db.get("posts", []) if p.get("research_date") == today_str and p.get("slot") in (1, 2, 3)],
        key=lambda x: int(x.get("slot", 9)),
    )
    issues = 0
    issue_lines: list[str] = []
    status_lines: list[str] = []
    for p in today_posts:
        status_lines.append(
            f"Slot {p.get('slot')}: {p.get('status')} | {clean_word_fit(p.get('headline', ''), 60)}"
        )
        if p.get("status") in ("Publishing Failed", "Revision Required"):
            issues += 1
            issue_lines.append(f"Slot {p.get('slot')} ({p.get('status')}): {p.get('headline')}")
        elif p.get("status") == "Published Successfully":
            # Verify LinkedIn URL if direct API provided one
            url = p.get("linkedin_post_url")
            if url:
                try:
                    r = requests.head(url, headers={"User-Agent": USER_AGENT}, timeout=10, allow_redirects=True)
                    p.setdefault("audit_log", []).append(f"{now_ist_iso()} | Verified URL HTTP {r.status_code}")
                except Exception as exc:
                    p.setdefault("audit_log", []).append(f"{now_ist_iso()} | URL check warning: {exc}")

    save_json(db_path, db)
    render_dashboard_files(repo_root, db, analytics, dry_run=False)
    if issue_lines:
        send_failure_alert(f"LinkedIn Daily Verification Alert ({today_str} IST)", issue_lines)
    else:
        send_notification(
            f"LinkedIn Daily Verification Summary ({today_str} IST)",
            status_lines or ["No LinkedIn slots generated yet for today."],
        )
    return 1 if issues else 0


def render_dashboard_files(
    repo_root: Path,
    db: dict,
    analytics: dict,
    dry_run: bool = False,
) -> None:
    """Generate Markdown report, GitHub Step Summary, and interactive HTML dashboard."""
    out_dir = repo_root / "reports" / ("sample_preview" if dry_run else "")
    out_dir.mkdir(parents=True, exist_ok=True)
    today_str = now_ist().date().isoformat()
    today_posts = sorted(
        [p for p in db.get("posts", []) if p.get("research_date") == today_str and p.get("slot") in (1, 2, 3)],
        key=lambda x: int(x.get("slot", 9)),
    )
    if not today_posts:
        today_posts = sorted(
            [p for p in db.get("posts", []) if p.get("slot") in (1, 2, 3)],
            key=lambda x: (x.get("research_date", ""), -int(x.get("slot", 9))),
            reverse=True,
        )[:3]

    md_lines = [
        f"# LinkedIn Daily Cybersecurity Content Dashboard ({today_str} IST)",
        "",
        f"- **Timezone:** {analytics.get('timezone', 'IST (UTC+5:30)')}",
        f"- **Historical Topics Tracked:** {len(db.get('posts', []))}",
        f"- **Analytics Status:** {analytics.get('analytics_note')}",
        "",
        "| Slot | Category | Topic | Score | Status | Scheduled (IST) | Published At |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for p in today_posts:
        sc = (p.get("scores") or {}).get("total_score", "—")
        md_lines.append(
            f"| {p.get('slot')} | {p.get('category_label')} | {p.get('headline')} | "
            f"{sc}/100 | **{p.get('status')}** | {p.get('scheduled_ist')} | "
            f"{p.get('published_at') or 'Pending'} |"
        )

    for p in today_posts:
        sc = p.get("scores") or {}
        md_lines.extend(
            [
                "",
                f"## Slot {p.get('slot')}: {p.get('headline')}",
                f"- **Topic ID:** `{p.get('topic_id')}` | **Status:** `{p.get('status')}`",
                f"- **QA Breakdown:** Tech `{sc.get('technical_accuracy', 0)}/30`, Credibility `{sc.get('research_credibility', 0)}/20`, Originality `{sc.get('originality', 0)}/20`, Content `{sc.get('content_quality', 0)}/15`, Visual `{sc.get('visual_quality', 0)}/15` -> **Total `{sc.get('total_score', 0)}/100`**",
                f"- **Image:** `{p.get('image_path')}`",
                f"- **LinkedIn URL:** {p.get('linkedin_post_url') or 'N/A (Make webhook / Pending)'}",
                "- **Sources:** " + ", ".join(s.get("url", "") for s in p.get("sources", [])),
                "",
                "```text",
                p.get("formatted_post", ""),
                "```",
            ]
        )

    md_text = "\n".join(md_lines) + "\n"
    (out_dir / "linkedin-daily-report.md").write_text(md_text, encoding="utf-8")

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_file and not dry_run:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(md_text)

    # Render standalone futuristic HTML dashboard
    cards_html = []
    for p in today_posts:
        sc = p.get("scores") or {}
        status = p.get("status", "Pending")
        badge_cls = "ok" if status in ("Approved", "Scheduled", "Published Successfully") else ("err" if "Failed" in status or "Revision" in status else "warn")
        src_html = "".join(
            f'<li><a href="{html.escape(s.get("url", ""))}" target="_blank">{html.escape(s.get("title", s.get("url", "")))}</a></li>'
            for s in p.get("sources", [])
        )
        audit_html = "".join(f"<li>{html.escape(a)}</li>" for a in p.get("audit_log", [])[-5:])
        img_rel = p.get("image_path", "")
        if dry_run:
            img_rel = img_rel.replace("reports/sample_preview/", "")
        else:
            img_rel = f"../{img_rel}"
        cards_html.append(
            f"""
            <article class="card">
              <div class="card-head">
                <span class="pill">SLOT {p.get('slot')} • {html.escape(p.get('category_label', ''))}</span>
                <span class="status {badge_cls}">{html.escape(status)}</span>
              </div>
              <h2>{html.escape(p.get('headline', ''))}</h2>
              <div class="scores">
                <span>Total: <strong>{sc.get('total_score', 0)}/100</strong></span>
                <span>Tech: {sc.get('technical_accuracy', 0)}/30</span>
                <span>Credibility: {sc.get('research_credibility', 0)}/20</span>
                <span>Originality: {sc.get('originality', 0)}/20</span>
                <span>Content: {sc.get('content_quality', 0)}/15</span>
                <span>Visual: {sc.get('visual_quality', 0)}/15</span>
              </div>
              <p class="meta">Scheduled: {html.escape(str(p.get('scheduled_ist')))} | Published: {html.escape(str(p.get('published_at') or 'Pending'))}</p>
              <img src="{html.escape(img_rel)}" alt="Visual diagram" />
              <pre>{html.escape(p.get('formatted_post', ''))}</pre>
              <h4>Verified Sources</h4><ul>{src_html}</ul>
              <h4>Audit Log</h4><ul class="audit">{audit_html}</ul>
            </article>
            """
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>SecureWithSiva — LinkedIn Daily Content Dashboard</title>
<style>
  body {{ margin:0; font-family: Inter, system-ui, sans-serif; background:#060b16; color:#e2e8f0; padding:24px; }}
  .wrap {{ max-width:1200px; margin:0 auto; }}
  h1 {{ color:#22d3ee; margin-bottom:6px; }}
  .sub {{ color:#94a3b8; margin-bottom:24px; font-size:14px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(340px, 1fr)); gap:20px; }}
  .card {{ background:#0b1528; border:1px solid rgba(56,189,248,0.22); border-radius:14px; padding:18px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:10px; flex-wrap:wrap; }}
  .pill {{ background:#0e7490; color:#e0f2fe; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; }}
  .status {{ padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
  .status.ok {{ background:#065f46; color:#d1fae5; }}
  .status.warn {{ background:#92400e; color:#fef3c7; }}
  .status.err {{ background:#7f1d1d; color:#fee2e2; }}
  .scores {{ display:flex; flex-wrap:wrap; gap:10px; font-size:12px; color:#38bdf8; margin-bottom:10px; }}
  .meta {{ font-size:12px; color:#94a3b8; }}
  img {{ width:100%; border-radius:10px; border:1px solid rgba(56,189,248,0.2); margin:10px 0; }}
  pre {{ white-space:pre-wrap; background:#060b16; padding:12px; border-radius:10px; font-size:13px; border:1px solid #1e293b; max-height:280px; overflow:auto; }}
  a {{ color:#38bdf8; }}
  .audit {{ font-size:12px; color:#94a3b8; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>SecureWithSiva — Daily LinkedIn Content Control Center</h1>
  <p class="sub">Generated: {html.escape(now_ist_iso())} | Baseline &amp; History Tracked: {len(db.get('posts', []))} topics | {html.escape(analytics.get('analytics_note', ''))}</p>
  <div class="grid">{''.join(cards_html)}</div>
</div>
</body>
</html>
"""
    (out_dir / "linkedin-dashboard.html").write_text(html_doc, encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LinkedIn 3-Post/Day Research, QA & Publishing Engine.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--base-url", type=str, default=os.environ.get("SITE_BASE_URL", DEFAULT_SITE_URL))
    parser.add_argument(
        "--mode",
        choices=["research-and-generate", "publish", "verify", "dashboard", "test-sample", "import-analytics"],
        required=True,
    )
    parser.add_argument("--slot", type=str, default="due", help="1, 2, 3, or due (for publish mode).")
    parser.add_argument("--metrics-csv", type=Path, default=None, help="CSV path for import-analytics mode.")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root = args.repo_root.resolve()
    if args.mode == "test-sample":
        return run_research_and_generate(repo_root, args.base_url, dry_run=True, force_today=True)
    if args.mode == "research-and-generate":
        return run_research_and_generate(repo_root, args.base_url, dry_run=args.dry_run, force_today=args.force)
    if args.mode == "publish":
        return run_publish(repo_root, args.slot, dry_run=args.dry_run)
    if args.mode == "verify":
        return run_verify_and_dashboard(repo_root)
    if args.mode == "import-analytics":
        analytics, count = import_analytics_csv(repo_root, csv_path=args.metrics_csv)
        print(f"[ok] Imported {count} analytics row(s). Refined slots: {analytics.get('recommended_slots')}")
        return 0
    if args.mode == "dashboard":
        db = seed_baseline_database(repo_root)
        analytics = load_json(repo_root / "data" / "linkedin_analytics.json", default_analytics())
        render_dashboard_files(repo_root, db, analytics, dry_run=args.dry_run)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
