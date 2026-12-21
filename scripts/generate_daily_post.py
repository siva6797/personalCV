#!/usr/bin/env python3
"""Daily AI cybersecurity blog generator for SecureWithSiva (Hugo Blox).

Fetches live trending cybersecurity issues across the web, avoids topics
already covered in ``content/post/``, generates a human-context technical
article with code blocks via Gemini, creates a ``featured.png`` cover image
(AI-generated with a sleek Pillow fallback), and writes a Hugo page bundle.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import random
import re
import sys
import textwrap
import time
from io import BytesIO
from pathlib import Path
from typing import List, Optional

import feedparser
import requests
import yaml
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field, ValidationError

USER_AGENT = "SecureWithSiva-AutoPoster/1.0 (+https://securewithsiva.website/)"
REQUEST_TIMEOUT = 15
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

SLOT_CATEGORIES = {
    1: {
        "key": "trending_cyber_tech",
        "label": "Trending Cybersecurity & Cyber Technology",
        "time_ist": "07:30 AM IST",
        "instruction": (
            "SLOT 1 (07:30 AM IST) — TRENDING CYBERSECURITY & CYBER TECHNOLOGY:\n"
            "Choose the SINGLE most timely, viral cybersecurity news story, breach, cloud security trend, "
            "DevSecOps shift, or Zero-Trust incident affecting the World Wide Web or tech platforms."
        ),
    },
    2: {
        "key": "vulnerabilities_cve_research",
        "label": "Recent Vulnerabilities, CVEs & Security Research",
        "time_ist": "12:30 PM IST",
        "instruction": (
            "SLOT 2 (12:30 PM IST) — RECENT VULNERABILITIES, CVEs & SECURITY RESEARCH:\n"
            "Choose a newly disclosed or actively exploited CVE or critical advisory from the candidates. "
            "Include ONLY verified CVE IDs present in the candidates, explain affected products, severity/impact, "
            "exploitation status, remediation steps, and defensive detection code."
        ),
    },
    3: {
        "key": "tools_ai_kali",
        "label": "Emerging Cybersecurity Tools, AI & Kali Linux",
        "time_ist": "05:00 PM IST",
        "instruction": (
            "SLOT 3 (05:00 PM IST) — EMERGING CYBERSECURITY TOOLS, AI & KALI LINUX:\n"
            "Choose a newly released or trending cybersecurity tool, AI-powered defense/audit utility, or Kali Linux tool "
            "from the candidates. Explain what it does, how it differs from older utilities, install/CLI setup code blocks, "
            "real SecOps/pentest use cases, and responsible authorized use."
        ),
    },
}

RSS_FEEDS = [
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", 8),
    ("Dark Reading", "https://www.darkreading.com/rss.xml", 6),
    (
        "Google News Cyber",
        "https://news.google.com/rss/search?q=cybersecurity+OR+%22data+breach%22+OR+ransomware+when:3d&hl=en-US&gl=US&ceid=US:en",
        6,
    ),
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/", 6),
    ("Krebs on Security", "https://krebsonsecurity.com/feed/", 5),
    ("SANS ISC Diary", "https://isc.sans.edu/rssfeed.xml", 4),
]
CISA_KEV_URL = (
    "https://www.cisa.gov/sites/default/files/feeds/"
    "known_exploited_vulnerabilities.json"
)

FALLBACK_TOPICS = [
    "OAuth 2.0 & Session Token Hijacking on Modern Web Apps",
    "Supply Chain Attacks on npm and PyPI Packages",
    "Misconfigured Cloud Storage & Exposed API Keys in Frontend Bundles",
    "DNS Cache Poisoning, Subdomain Takeovers, and Dangling Records",
    "AI-Powered Phishing & Adversary-in-the-Middle MFA Bypass",
]


class DiagramNode(BaseModel):
    """Concrete system component or actor in the topic's concept visualization."""

    label: str = Field(
        description="Short component/actor name (max 22 chars), e.g., 'GitHub Actions Runner'."
    )
    sublabel: str = Field(
        description="Concise 1-line role or action (max 48 chars), e.g., 'Runs rogue workflow PR'."
    )
    icon: str = Field(
        description="One of: attacker, server, cloud, key, shield, code, mobile, database, lock, globe."
    )
    role: str = Field(
        description="One of: threat, target, impact, defense."
    )


class VisualDiagram(BaseModel):
    """Structured topic-specific concept visualization aligned to the article."""

    diagram_layout: str = Field(
        description=(
            "Best visual architecture layout for this story—one of: "
            "kill_chain, blast_radius, stack_xray, dual_reality, reverse_takeover."
        )
    )
    affected_layer: str = Field(
        description="Short category/layer label (2-3 words), e.g., 'Android Firmware'."
    )
    diagram_title: str = Field(
        description="Clear 5-10 word title explaining what the visual shows."
    )
    theme_accent: str = Field(
        description="One of: crimson, amber, cyan, violet, emerald."
    )
    nodes: List[DiagramNode] = Field(
        description="Exactly 4 concrete architectural nodes specific to this incident/concept."
    )
    edge_labels: List[str] = Field(
        description="Exactly 3 short labels (2-4 words each) describing data/attack flow arrows between nodes."
    )
    defense_banner: str = Field(
        description="One clear sentence (max 95 chars) summarizing how defense stops this specific attack."
    )
    defense_steps: List[str] = Field(
        description="Exactly 3 short actionable mitigation steps (max 36 chars each)."
    )


class GeneratedPost(BaseModel):
    """Structured blog post returned by Gemini."""

    title: str = Field(description="Clear, engaging blog post title.")
    subtitle: str = Field(description="Concise 1-line subtitle explaining the hook.")
    summary: str = Field(
        description="2-3 sentence summary for listing cards and search engines."
    )
    slug: str = Field(
        description="Lowercase kebab-case URL slug, max 60 chars, ASCII letters/digits/hyphens only."
    )
    tags: List[str] = Field(
        description="3 to 6 relevant PascalCase or concise tags, always including CyberSecurity."
    )
    categories: List[str] = Field(
        description="1 to 3 categories such as CyberSecurity, WebSecurity, CloudSecurity."
    )
    image_prompt: str = Field(
        description=(
            "Detailed visual prompt for a topic-specific 16:9 technical visual explanation illustration "
            "showing the concrete architecture/components of this exact threat and defense, "
            "with no embedded text, no letters, no logos, and no watermarks."
        )
    )
    visual_diagram: VisualDiagram = Field(
        description="Topic-specific 3-step attack vs. 3-step defense visual breakdown."
    )
    body_markdown: str = Field(
        description=(
            "Full Markdown article body (without frontmatter) written in a warm, simple human tone "
            "with real-world impact, clear technical breakdown, defensive code blocks, mitigation checklist, "
            "and a References section using verified URLs."
        )
    )


def clean_html(raw: str) -> str:
    """Strip HTML tags and collapse whitespace."""
    text = html.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def sanitize_slug(raw_slug: str, fallback_title: str) -> str:
    """Normalize a slug to lowercase ASCII kebab-case."""
    candidate = (raw_slug or fallback_title).lower()
    candidate = re.sub(r"[^a-z0-9]+", "-", candidate).strip("-")
    candidate = re.sub(r"-{2,}", "-", candidate)
    return (candidate[:60].strip("-")) or "daily-cybersecurity-brief"


def collect_existing_posts(posts_dir: Path) -> tuple[list[str], set[str], dict[str, set[int]]]:
    """Return existing titles, folder names, and occupied slot numbers per YYYY-MM-DD."""
    titles: list[str] = []
    folders: set[str] = set()
    slots_by_date: dict[str, set[int]] = {}
    if not posts_dir.exists():
        return titles, folders, slots_by_date

    for entry in sorted(posts_dir.iterdir()):
        if entry.name.startswith("_"):
            continue
        folders.add(entry.name.lower())
        date_match = re.match(r"^(\d{4}-\d{2}-\d{2})-", entry.name)
        folder_date = date_match.group(1) if date_match else None
        md_file = entry / "index.md" if entry.is_dir() else entry
        if not md_file.is_file() or md_file.suffix.lower() != ".md":
            continue
        try:
            content = md_file.read_text(encoding="utf-8", errors="ignore")
            match = re.match(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
            if match:
                meta = yaml.safe_load(match.group(1)) or {}
                if isinstance(meta, dict):
                    if folder_date:
                        slot_val = meta.get("slot")
                        slot_int = int(slot_val) if str(slot_val).isdigit() and int(slot_val) in (1, 2, 3) else 1
                        slots_by_date.setdefault(folder_date, set()).add(slot_int)
                    if meta.get("title"):
                        titles.append(str(meta["title"]).strip())
                        continue
        except Exception:
            pass
        if folder_date:
            slots_by_date.setdefault(folder_date, set()).add(1)
        titles.append(entry.stem if entry.is_file() else entry.name)
    return titles, folders, slots_by_date


def resolve_slot(slot_arg: str, now_ist: dt.datetime) -> int:
    """Resolve slot 1 (7:30 AM IST), 2 (12:30 PM IST), or 3 (5:00 PM IST)."""
    if str(slot_arg).strip() in ("1", "2", "3"):
        return int(slot_arg)
    # Auto-resolve from IST time of day
    if now_ist.hour < 11:
        return 1
    if now_ist.hour < 16:
        return 2
    return 3


def fetch_cisa_kev(limit: int = 8) -> list[dict]:
    """Fetch the newest entries from CISA's Known Exploited Vulnerabilities catalog."""
    items: list[dict] = []
    try:
        resp = requests.get(
            CISA_KEV_URL,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        vulns = resp.json().get("vulnerabilities", [])
        vulns.sort(key=lambda v: v.get("dateAdded", ""), reverse=True)
        for v in vulns[:limit]:
            cve = v.get("cveID", "")
            items.append(
                {
                    "source": "CISA KEV",
                    "title": f"{cve}: {v.get('vendorProject', '')} {v.get('product', '')} - {v.get('vulnerabilityName', '')}".strip(),
                    "link": f"https://nvd.nist.gov/vuln/detail/{cve}" if cve else "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                    "published": v.get("dateAdded", ""),
                    "summary": f"{v.get('shortDescription', '')} Action: {v.get('requiredAction', '')}".strip(),
                }
            )
    except Exception as exc:
        print(f"[warn] CISA KEV fetch failed: {exc}", file=sys.stderr)
    return items


def fetch_rss_feeds() -> list[dict]:
    """Fetch recent entries from trusted cybersecurity RSS feeds."""
    items: list[dict] = []
    headers = {"User-Agent": USER_AGENT}
    for name, url, limit in RSS_FEEDS:
        try:
            resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries[:limit]:
                title = clean_html(getattr(entry, "title", ""))
                link = getattr(entry, "link", "").strip()
                summary = clean_html(
                    getattr(entry, "summary", "") or getattr(entry, "description", "")
                )[:450]
                published = getattr(entry, "published", "") or getattr(entry, "updated", "")
                if title and link:
                    items.append(
                        {
                            "source": name,
                            "title": title,
                            "link": link,
                            "published": published,
                            "summary": summary,
                        }
                    )
        except Exception as exc:
            print(f"[warn] RSS fetch failed for {name}: {exc}", file=sys.stderr)
    return items


def build_prompt(
    candidates: list[dict],
    existing_titles: list[str],
    topic_override: Optional[str],
    today_str: str,
    slot: int = 1,
) -> str:
    """Build the editorial prompt for Gemini aligned to Slot 1/2/3."""
    existing_block = "\n".join(f"- {t}" for t in existing_titles[-80:]) or "- (none)"
    slot_info = SLOT_CATEGORIES.get(slot, SLOT_CATEGORIES[1])

    if topic_override:
        topic_section = (
            f"USER-REQUESTED TOPIC OVERRIDE:\n{topic_override}\n\n"
            "Use the live trending items below only as supporting context if relevant."
        )
    else:
        topic_section = (
            f"{slot_info['instruction']}\n"
            "Do NOT repeat or closely overlap any topic already covered in the existing posts list."
        )

    candidate_lines = []
    for idx, item in enumerate(candidates[:25], start=1):
        item_url = item.get("url") or item.get("link") or ""
        item_pub = item.get("published_date") or item.get("published") or ""
        candidate_lines.append(
            f"[{idx}] Source: {item['source']} | Date: {item_pub}\n"
            f"    Title: {item['title']}\n"
            f"    URL: {item_url}\n"
            f"    Summary: {item['summary']}"
        )
    candidates_block = "\n\n".join(candidate_lines) if candidate_lines else (
        "Live feeds unavailable. Pick one fresh topic from: "
        + "; ".join(FALLBACK_TOPICS)
    )

    return f"""You are writing a daily cybersecurity blog post for https://securewithsiva.website/ (date: {today_str}).

{topic_section}

EXISTING POSTS (avoid repeating these topics):
{existing_block}

LIVE TRENDING CYBERSECURITY CANDIDATES:
{candidates_block}

WRITING & FORMAT REQUIREMENTS:
1. **Tone & Viral News Context**: Simple, warm, engaging human tone—like a security engineer breaking down today's big viral cyber story over coffee for developers and everyday internet users. Open with why everyone is talking about this incident right now and its real-world impact. Never use meta-phrases like "Human Context" or "The Human Context" in headings or prose.
2. **Comprehensive Detail**: Go deep enough to genuinely educate the reader (roughly 1,100–1,600 words), organized with clear, topic-appropriate `###` headings such as:
   - `### Why Everyone Is Talking About This` (or a crisp topic-specific opening heading)
   - `### What Actually Happened Under the Hood`
   - `### Practical Walkthrough & Code Examples`
   - `### How to Protect Yourself and Your Team`
   - `### Key Takeaways` (always format as 3–4 concise bullet points starting with `- `)
   - `### References`
3. **Code Blocks**: Include 2–3 clear, accurate fenced code blocks (with language tags like `bash`, `python`, `nginx`, `yaml`, or `javascript`) showing how the issue manifests conceptually or how to detect, verify, and harden against it—followed by brief, plain-English explanations. Keep all code strictly defensive, educational, and non-weaponized (no exploit payloads).
4. **Verified References**: In `### References`, cite only real URLs present in the candidate list above (plus `https://securewithsiva.website/`). Do not invent or guess URLs.
5. **Hugo Compatibility**:
   - Do NOT include YAML frontmatter in `body_markdown`.
   - Do NOT start `body_markdown` with an H1 (`# Title`), because Hugo renders the page title from frontmatter.
   - End `body_markdown` with:
     ```
     {{{{% callout note %}}}}
     **Note:** This article is for educational and defensive cybersecurity awareness purposes only. Stay updated at [SecureWithSiva](https://securewithsiva.website/).
     {{{{% /callout %}}}}
     ```
6. **Concept Visualization (`image_prompt` + `visual_diagram`)**:
   - `image_prompt`: Describe a concrete, visually distinct 16:9 editorial technical illustration that **visually explains this exact incident** (showing the real actors, systems, and protection—zero embedded text/letters/logos).
   - `visual_diagram`: Pick the best `diagram_layout` (`kill_chain`, `blast_radius`, `stack_xray`, `dual_reality`, or `reverse_takeover`) for this story, populate 4 specific `nodes` with accurate `icon` and `role`, 3 `edge_labels` describing the arrow flow, `defense_banner`, and 3 `defense_steps`. Make sure every node and arrow reflects the real architecture of THIS exact post.
"""


DEFAULT_TEXT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
]
DEFAULT_IMAGE_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-nano-banana-3",
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-lite-image",
    "gemini-nano-banana-2.1",
    "gemini-3-pro-image",
]


def _unique_models(primary: str, fallbacks: list[str]) -> list[str]:
    """Return deduplicated model list starting with primary."""
    ordered = [primary.strip()] if primary and primary.strip() else []
    ordered.extend(fallbacks)
    return list(dict.fromkeys(m for m in ordered if m))


def _discover_text_models(client: genai.Client) -> list[str]:
    """Query the API for available Gemini text models as a last-resort fallback."""
    discovered: list[str] = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if "gemini" in name and "image" not in name and "embedding" not in name:
                if not actions or "generateContent" in actions:
                    discovered.append(name)
    except Exception as exc:
        print(f"[warn] Model discovery failed: {exc}", file=sys.stderr)
    # Prefer flash models first
    discovered.sort(key=lambda n: ("flash" not in n, n), reverse=False)
    return discovered[:5]


def _is_not_found_error(exc: Exception) -> bool:
    return getattr(exc, "code", None) == 404 or "NOT_FOUND" in str(exc)


def _is_transient_api_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    text = str(exc).upper()
    return code in (429, 500, 502, 503, 504) or any(
        token in text
        for token in (
            "UNAVAILABLE",
            "RESOURCE_EXHAUSTED",
            "HIGH DEMAND",
            "DEADLINE_EXCEEDED",
            "INTERNAL",
        )
    )


def generate_post_content(
    client: genai.Client,
    text_model: str,
    prompt: str,
    max_retries_per_model: int = 3,
    retry_delays: tuple[int, ...] = (5, 15),
) -> GeneratedPost:
    """Call Gemini with transient-error retries and automatic model fallbacks."""
    candidates = _unique_models(text_model, DEFAULT_TEXT_MODELS)
    tried: set[str] = set()
    last_exc: Optional[Exception] = None

    for attempt_round in range(2):
        for model_name in candidates:
            if model_name in tried:
                continue
            tried.add(model_name)

            for attempt in range(1, max_retries_per_model + 1):
                try:
                    print(
                        f"[info] Generating article with {model_name} "
                        f"(attempt {attempt}/{max_retries_per_model})..."
                    )
                    response = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=GeneratedPost,
                            temperature=0.6,
                        ),
                    )
                    if response.parsed is not None:
                        return response.parsed
                    return GeneratedPost.model_validate_json(response.text)
                except (genai_errors.APIError, ValidationError, ValueError) as exc:
                    last_exc = exc
                    if isinstance(exc, genai_errors.APIError) and _is_not_found_error(exc):
                        print(
                            f"[warn] Text model {model_name} unavailable ({exc}); trying fallback...",
                            file=sys.stderr,
                        )
                        break
                    if isinstance(exc, (ValidationError, ValueError)) or _is_transient_api_error(exc):
                        if attempt < max_retries_per_model:
                            base_delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
                            wait_s = base_delay + random.uniform(0.0, 3.0)
                            print(
                                f"[warn] Transient Gemini API error on {model_name} ({exc}); "
                                f"retrying in {wait_s:.1f}s...",
                                file=sys.stderr,
                            )
                            time.sleep(wait_s)
                            continue
                        print(
                            f"[warn] {model_name} remained overloaded after {max_retries_per_model} "
                            "attempts; trying fallback model...",
                            file=sys.stderr,
                        )
                        break
                    raise
        if attempt_round == 0:
            candidates = _discover_text_models(client)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No Gemini text models succeeded.")


def _discover_image_models(client: genai.Client) -> list[str]:
    """Query the API for available Gemini/Imagen image-generation models."""
    discovered: list[str] = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            lower = name.lower()
            if any(tok in lower for tok in ("image", "nano-banana", "imagen")):
                discovered.append(name)
    except Exception as exc:
        print(f"[warn] Image model discovery failed: {exc}", file=sys.stderr)
    return discovered[:6]


def generate_ai_cover(
    client: genai.Client,
    image_model: str,
    image_prompt: str,
    output_path: Path,
) -> bool:
    """Generate a 1200x630 topic-specific cover illustration with Gemini and save as PNG."""
    full_prompt = (
        f"{image_prompt}. Wide 16:9 visual explanation illustration for a cybersecurity blog, "
        "clear architectural storytelling showing components and protection, crisp lighting, "
        "strictly no text, no words, no letters, no numbers, no watermarks."
    )
    candidates = _unique_models(
        image_model, DEFAULT_IMAGE_MODELS + _discover_image_models(client)
    )
    for model_name in candidates:
        try:
            print(f"[info] Trying cover image generation with {model_name}...")
            if model_name.lower().startswith("imagen"):
                img_resp = client.models.generate_images(
                    model=model_name,
                    prompt=full_prompt,
                    config=types.GenerateImagesConfig(
                        number_of_images=1,
                        aspect_ratio="16:9",
                    ),
                )
                for gen_img in getattr(img_resp, "generated_images", None) or []:
                    raw_bytes = getattr(getattr(gen_img, "image", None), "image_bytes", None)
                    if raw_bytes:
                        img = Image.open(BytesIO(raw_bytes)).convert("RGB")
                        img = img.resize((1200, 630), Image.Resampling.LANCZOS)
                        img.save(output_path, format="PNG", optimize=True)
                        return True
                continue

            response = client.models.generate_content(
                model=model_name,
                contents=full_prompt,
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="16:9"),
                ),
            )
            for candidate in response.candidates or []:
                for part in candidate.content.parts or []:
                    if part.inline_data and part.inline_data.data:
                        img = Image.open(BytesIO(part.inline_data.data)).convert("RGB")
                        img = img.resize((1200, 630), Image.Resampling.LANCZOS)
                        img.save(output_path, format="PNG", optimize=True)
                        return True
        except Exception as exc:
            print(f"[warn] AI cover generation failed ({model_name}): {exc}", file=sys.stderr)
    return False


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    """Load a clean sans-serif font available on Linux/Windows, or fallback to default."""
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


VISUAL_THEMES = {
    "crimson": {
        "bg_top": (18, 12, 24),
        "bg_bot": (11, 16, 30),
        "grid": (38, 24, 48),
        "accent": (244, 63, 94),
        "pill_bg": (136, 19, 55),
        "pill_fg": (255, 228, 230),
    },
    "amber": {
        "bg_top": (20, 17, 14),
        "bg_bot": (12, 17, 28),
        "grid": (44, 36, 26),
        "accent": (245, 158, 11),
        "pill_bg": (146, 64, 14),
        "pill_fg": (254, 243, 199),
    },
    "cyan": {
        "bg_top": (10, 19, 32),
        "bg_bot": (12, 26, 44),
        "grid": (22, 46, 72),
        "accent": (6, 182, 212),
        "pill_bg": (14, 116, 144),
        "pill_fg": (224, 242, 254),
    },
    "violet": {
        "bg_top": (17, 13, 32),
        "bg_bot": (12, 18, 34),
        "grid": (38, 30, 66),
        "accent": (168, 85, 247),
        "pill_bg": (107, 33, 168),
        "pill_fg": (243, 232, 255),
    },
    "emerald": {
        "bg_top": (9, 22, 22),
        "bg_bot": (11, 18, 32),
        "grid": (20, 52, 50),
        "accent": (16, 185, 129),
        "pill_bg": (6, 95, 70),
        "pill_fg": (209, 250, 229),
    },
}


ROLE_STYLES = {
    "threat": {
        "border": (239, 68, 68),
        "card_bg": (34, 20, 36),
        "icon_bg": (127, 29, 29),
        "icon_fg": (254, 202, 202),
        "tag": "THREAT",
    },
    "target": {
        "border": (245, 158, 11),
        "card_bg": (30, 26, 38),
        "icon_bg": (120, 53, 15),
        "icon_fg": (254, 243, 199),
        "tag": "TARGET",
    },
    "impact": {
        "border": (244, 63, 94),
        "card_bg": (36, 18, 34),
        "icon_bg": (136, 19, 55),
        "icon_fg": (255, 228, 230),
        "tag": "IMPACT",
    },
    "defense": {
        "border": (16, 185, 129),
        "card_bg": (15, 34, 44),
        "icon_bg": (6, 95, 70),
        "icon_fg": (167, 243, 208),
        "tag": "DEFENSE",
    },
}

LAYOUT_LABELS = {
    "kill_chain": "ATTACK CHAIN EXPLAINER",
    "blast_radius": "BLAST RADIUS ARCHITECTURE",
    "stack_xray": "SYSTEM STACK X-RAY",
    "dual_reality": "VULNERABLE VS HARDENED",
    "reverse_takeover": "COMMAND LOOP VISUALIZATION",
}


def _draw_icon(
    draw: ImageDraw.ImageDraw, icon_name: str, cx: int, cy: int, color: tuple[int, int, int]
) -> None:
    """Draw a crisp geometric vector icon centered at (cx, cy) within ~26x26."""
    kind = (icon_name or "server").lower().strip()
    if kind == "shield":
        pts = [(cx, cy - 12), (cx + 10, cy - 8), (cx + 9, cy + 2), (cx, cy + 12), (cx - 9, cy + 2), (cx - 10, cy - 8)]
        draw.polygon(pts, outline=color, width=2)
        draw.line([(cx - 4, cy), (cx - 1, cy + 4), (cx + 5, cy - 4)], fill=color, width=2)
    elif kind == "key":
        draw.ellipse((cx - 11, cy - 6, cx - 1, cy + 4), outline=color, width=2)
        draw.line([(cx - 1, cy - 1), (cx + 11, cy - 1)], fill=color, width=2)
        draw.line([(cx + 6, cy - 1), (cx + 6, cy + 5)], fill=color, width=2)
        draw.line([(cx + 10, cy - 1), (cx + 10, cy + 4)], fill=color, width=2)
    elif kind == "lock":
        draw.arc((cx - 6, cy - 12, cx + 6, cy + 1), start=180, end=360, fill=color, width=2)
        draw.rounded_rectangle((cx - 9, cy - 3, cx + 9, cy + 10), radius=3, outline=color, width=2)
        draw.ellipse((cx - 2, cy + 2, cx + 2, cy + 5), fill=color)
    elif kind == "attacker":
        draw.polygon([(cx, cy - 11), (cx + 11, cy + 9), (cx - 11, cy + 9)], outline=color, width=2)
        draw.line([(cx, cy - 4), (cx, cy + 3)], fill=color, width=2)
        draw.ellipse((cx - 1, cy + 5, cx + 1, cy + 7), fill=color)
    elif kind == "code":
        draw.line([(cx - 5, cy - 6), (cx - 11, cy), (cx - 5, cy + 6)], fill=color, width=2)
        draw.line([(cx + 5, cy - 6), (cx + 11, cy), (cx + 5, cy + 6)], fill=color, width=2)
        draw.line([(cx + 2, cy - 8), (cx - 2, cy + 8)], fill=color, width=2)
    elif kind == "mobile":
        draw.rounded_rectangle((cx - 7, cy - 11, cx + 7, cy + 11), radius=3, outline=color, width=2)
        draw.line([(cx - 4, cy - 7), (cx + 4, cy - 7)], fill=color, width=1)
        draw.ellipse((cx - 1, cy + 7, cx + 1, cy + 9), fill=color)
    elif kind == "database":
        draw.ellipse((cx - 10, cy - 10, cx + 10, cy - 4), outline=color, width=2)
        draw.line([(cx - 10, cy - 7), (cx - 10, cy + 7)], fill=color, width=2)
        draw.line([(cx + 10, cy - 7), (cx + 10, cy + 7)], fill=color, width=2)
        draw.arc((cx - 10, cy - 3, cx + 10, cy + 3), start=0, end=180, fill=color, width=2)
        draw.arc((cx - 10, cy + 4, cx + 10, cy + 10), start=0, end=180, fill=color, width=2)
    elif kind == "cloud":
        draw.arc((cx - 11, cy - 4, cx - 1, cy + 7), start=90, end=270, fill=color, width=2)
        draw.arc((cx - 6, cy - 10, cx + 6, cy + 2), start=180, end=360, fill=color, width=2)
        draw.arc((cx + 2, cy - 4, cx + 11, cy + 7), start=270, end=90, fill=color, width=2)
        draw.line([(cx - 6, cy + 7), (cx + 7, cy + 7)], fill=color, width=2)
    elif kind == "globe":
        draw.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), outline=color, width=2)
        draw.ellipse((cx - 5, cy - 10, cx + 5, cy + 10), outline=color, width=1)
        draw.line([(cx - 10, cy), (cx + 10, cy)], fill=color, width=1)
    else:  # server
        draw.rounded_rectangle((cx - 10, cy - 10, cx + 10, cy - 2), radius=2, outline=color, width=2)
        draw.rounded_rectangle((cx - 10, cy + 2, cx + 10, cy + 10), radius=2, outline=color, width=2)
        draw.ellipse((cx - 6, cy - 7, cx - 4, cy - 5), fill=color)
        draw.ellipse((cx - 6, cy + 5, cx - 4, cy + 7), fill=color)


def _draw_arrow_line(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: tuple[int, int, int],
    bidirectional: bool = False,
) -> None:
    """Draw a directional (or bidirectional) arrow line between two points."""
    import math

    draw.line([(x1, y1), (x2, y2)], fill=color, width=3)
    angle = math.atan2(y2 - y1, x2 - x1)
    head = 10
    for sign in (-1, 1) if bidirectional else (1,):
        tip_x, tip_y = (x2, y2) if sign == 1 else (x1, y1)
        a = angle if sign == 1 else angle + math.pi
        p1 = (tip_x - head * math.cos(a - 0.45), tip_y - head * math.sin(a - 0.45))
        p2 = (tip_x - head * math.cos(a + 0.45), tip_y - head * math.sin(a + 0.45))
        draw.polygon([(tip_x, tip_y), p1, p2], fill=color)


def _draw_edge_pill(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    text: str,
    font: ImageFont.ImageFont,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    border: tuple[int, int, int],
) -> None:
    """Draw a compact centered label pill on top of an arrow."""
    label = (text or "")[:24]
    if not label:
        return
    bbox = draw.textbbox((0, 0), label, font=font)
    w = (bbox[2] - bbox[0]) + 18
    h = 24
    draw.rounded_rectangle(
        (cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2),
        radius=6,
        fill=bg,
        outline=border,
        width=1,
    )
    draw.text((cx, cy), label, font=font, fill=fg, anchor="mm")


def _draw_node_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    node: DiagramNode,
    font_tag: ImageFont.ImageFont,
    font_title: ImageFont.ImageFont,
    font_sub: ImageFont.ImageFont,
    compact_horizontal: bool = False,
) -> None:
    """Draw an architectural node card with icon, role pill, label, and sublabel."""
    x1, y1, x2, y2 = box
    style = ROLE_STYLES.get((node.role or "target").lower().strip(), ROLE_STYLES["target"])
    draw.rounded_rectangle(
        box, radius=12, fill=style["card_bg"], outline=style["border"], width=2
    )

    if compact_horizontal:
        # Icon on left, label + sublabel on right (auto-fit wrap width to card width)
        icx, icy = x1 + 32, (y1 + y2) // 2
        draw.ellipse((icx - 20, icy - 20, icx + 20, icy + 20), fill=style["icon_bg"])
        _draw_icon(draw, node.icon, icx, icy, style["icon_fg"])
        tx = x1 + 64
        avail_px = max(140, x2 - tx - 14)
        max_title_chars = max(16, int(avail_px / 9.5))
        max_sub_chars = max(20, int(avail_px / 7.4))
        draw.text((tx, y1 + 14), (node.label or "")[:max_title_chars], font=font_title, fill=(248, 250, 252))
        sub_lines = textwrap.wrap(node.sublabel or "", width=max_sub_chars)[:2]
        sy = y1 + 42
        for sl in sub_lines:
            draw.text((tx, sy), sl, font=font_sub, fill=(203, 213, 225))
            sy += 19
        return

    # Vertical card (icon badge at top, label + sublabel below)
    icx, icy = x1 + 32, y1 + 30
    draw.ellipse((icx - 19, icy - 19, icx + 19, icy + 19), fill=style["icon_bg"])
    _draw_icon(draw, node.icon, icx, icy, style["icon_fg"])

    tag_text = style["tag"]
    tb = draw.textbbox((0, 0), tag_text, font=font_tag)
    tw = (tb[2] - tb[0]) + 16
    draw.rounded_rectangle(
        (x2 - tw - 12, y1 + 16, x2 - 12, y1 + 38),
        radius=5,
        fill=style["icon_bg"],
    )
    draw.text((x2 - 12 - tw // 2, y1 + 27), tag_text, font=font_tag, fill=style["icon_fg"], anchor="mm")

    title_lines = textwrap.wrap(node.label or "", width=18)[:2]
    ty = y1 + 64
    for tl in title_lines:
        draw.text((x1 + 14, ty), tl, font=font_title, fill=(248, 250, 252))
        ty += 24

    sub_lines = textwrap.wrap(node.sublabel or "", width=24)[:3]
    sy = max(ty + 6, y1 + 114)
    for sl in sub_lines:
        if sy + 18 <= y2 - 10:
            draw.text((x1 + 14, sy), sl, font=font_sub, fill=(203, 213, 225))
            sy += 19


def _draw_defense_panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    heading: str,
    banner: str,
    steps: list[str],
    font_hdr: ImageFont.ImageFont,
    font_banner: ImageFont.ImageFont,
    font_step: ImageFont.ImageFont,
    horizontal: bool = False,
) -> None:
    """Draw a green/cyan Defense & Mitigation panel (either right sidebar or bottom strip)."""
    x1, y1, x2, y2 = box
    draw.rounded_rectangle(
        box, radius=12, fill=(13, 29, 42), outline=(16, 185, 129), width=2
    )
    draw.ellipse((x1 + 16, y1 + 14, x1 + 48, y1 + 46), fill=(6, 95, 70))
    _draw_icon(draw, "shield", x1 + 32, y1 + 30, (167, 243, 208))
    draw.text((x1 + 58, y1 + 21), heading, font=font_hdr, fill=(167, 243, 208))

    if horizontal:
        draw.text((x1 + 18, y1 + 56), (banner or "")[:98], font=font_banner, fill=(241, 245, 249))
        pill_y = y1 + 88
        pill_w = (x2 - x1 - 56) // 3
        for idx, step in enumerate(steps[:3]):
            px1 = x1 + 16 + idx * (pill_w + 12)
            px2 = px1 + pill_w
            draw.rounded_rectangle(
                (px1, pill_y, px2, y2 - 14),
                radius=8,
                fill=(18, 44, 58),
                outline=(16, 185, 129),
                width=1,
            )
            draw.text(
                ((px1 + px2) // 2, (pill_y + y2 - 14) // 2),
                f"{idx + 1}. {step[:30]}",
                font=font_step,
                fill=(226, 232, 240),
                anchor="mm",
            )
        return

    banner_lines = textwrap.wrap(banner or "", width=34)[:3]
    by = y1 + 60
    for bl in banner_lines:
        draw.text((x1 + 18, by), bl, font=font_banner, fill=(226, 232, 240))
        by += 22

    sy = max(by + 16, y1 + 140)
    card_h = 68
    for idx, step in enumerate(steps[:3]):
        if sy + card_h > y2 - 12:
            break
        draw.rounded_rectangle(
            (x1 + 16, sy, x2 - 16, sy + card_h),
            radius=8,
            fill=(18, 44, 58),
            outline=(51, 65, 85),
            width=1,
        )
        draw.ellipse((x1 + 28, sy + 18, x1 + 54, sy + 44), fill=(16, 185, 129))
        draw.text((x1 + 41, sy + 31), str(idx + 1), font=font_step, fill=(255, 255, 255), anchor="mm")
        step_lines = textwrap.wrap(step, width=25)[:2]
        ty = sy + 13 if len(step_lines) == 2 else sy + 23
        for sl in step_lines:
            draw.text((x1 + 64, ty), sl, font=font_step, fill=(248, 250, 252))
            ty += 20
        sy += card_h + 14


def _normalize_nodes(diagram: VisualDiagram) -> list[DiagramNode]:
    """Ensure exactly 4 nodes are available for rendering any layout."""
    nodes = list(diagram.nodes[:4])
    defaults = [
        DiagramNode(label="Threat Actor", sublabel="Initiates attack vector.", icon="attacker", role="threat"),
        DiagramNode(label="Target Service", sublabel="Processes untrusted request.", icon="server", role="target"),
        DiagramNode(label="Exposed Asset", sublabel="Secrets or data impacted.", icon="key", role="impact"),
        DiagramNode(label="Security Control", sublabel="Blocks & monitors flow.", icon="shield", role="defense"),
    ]
    while len(nodes) < 4:
        nodes.append(defaults[len(nodes)])
    return nodes


def generate_visual_explainer_cover(
    diagram: VisualDiagram,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a topic-aligned 1200x630 concept visualization PNG across 5 layouts."""
    width, height = 1200, 630
    theme = VISUAL_THEMES.get((diagram.theme_accent or "").lower().strip(), VISUAL_THEMES["cyan"])
    layout = (diagram.diagram_layout or "kill_chain").lower().strip()
    if layout not in LAYOUT_LABELS:
        layout = "kill_chain"

    img = Image.new("RGB", (width, height), theme["bg_top"])
    draw = ImageDraw.Draw(img)

    # Subtle vertical gradient + technical grid
    for y in range(0, height, 4):
        ratio = y / height
        r = int(theme["bg_top"][0] * (1 - ratio) + theme["bg_bot"][0] * ratio)
        g = int(theme["bg_top"][1] * (1 - ratio) + theme["bg_bot"][1] * ratio)
        b = int(theme["bg_top"][2] * (1 - ratio) + theme["bg_bot"][2] * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b), width=4)

    for x in range(0, width, 60):
        draw.line([(x, 0), (x, height)], fill=theme["grid"], width=1)
    for y in range(0, height, 60):
        draw.line([(0, y), (width, y)], fill=theme["grid"], width=1)

    font_pill = _load_font(15, bold=True)
    font_title = _load_font(29, bold=True)
    font_hdr = _load_font(17, bold=True)
    font_node_title = _load_font(18, bold=True)
    font_node_sub = _load_font(14, bold=False)
    font_edge = _load_font(13, bold=True)
    font_step = _load_font(15, bold=True)
    font_footer = _load_font(16, bold=True)

    # Top accent bar + layer pill + layout badge + diagram title
    draw.rectangle((0, 0, width, 6), fill=theme["accent"])
    pill_label = (diagram.affected_layer or "WEB SECURITY").upper()[:26]
    pb = draw.textbbox((0, 0), pill_label, font=font_pill)
    pill_w = (pb[2] - pb[0]) + 28
    draw.rounded_rectangle((48, 22, 48 + pill_w, 50), radius=6, fill=theme["pill_bg"])
    draw.text((48 + pill_w // 2, 36), pill_label, font=font_pill, fill=theme["pill_fg"], anchor="mm")

    mode_label = LAYOUT_LABELS[layout]
    mb = draw.textbbox((0, 0), mode_label, font=font_pill)
    mw = (mb[2] - mb[0]) + 24
    draw.rounded_rectangle(
        (1152 - mw, 22, 1152, 50), radius=6, fill=(15, 23, 42), outline=theme["accent"], width=1
    )
    draw.text((1152 - mw // 2, 36), mode_label, font=font_pill, fill=theme["accent"], anchor="mm")

    title_lines = textwrap.wrap(diagram.diagram_title or "Cybersecurity Concept Breakdown", width=64)[:2]
    ty = 64 if len(title_lines) == 1 else 58
    for line in title_lines:
        draw.text((48, ty), line, font=font_title, fill=(248, 250, 252))
        ty += 33

    nodes = _normalize_nodes(diagram)
    edges = [(e or "flows to")[:22] for e in (diagram.edge_labels or [])]
    while len(edges) < 3:
        edges.append("targets")
    steps = list(diagram.defense_steps[:3]) or ["Apply Security Patch", "Enforce Least Privilege", "Monitor Logs"]

    if layout == "kill_chain":
        # 4 horizontal nodes with 76px gaps; draw cards first, then arrows & pills on top
        xs = [(48, 268), (344, 564), (640, 860), (936, 1152)]
        for idx, (x1, x2) in enumerate(xs):
            _draw_node_card(draw, (x1, 138, x2, 370), nodes[idx], font_pill, font_node_title, font_node_sub)
        for idx in range(3):
            x2 = xs[idx][1]
            nx1 = xs[idx + 1][0]
            _draw_arrow_line(draw, x2 + 2, 254, nx1 - 2, 254, theme["accent"])
            _draw_edge_pill(
                draw, (x2 + nx1) // 2, 224, edges[idx], font_edge,
                (15, 23, 42), (248, 250, 252), theme["accent"]
            )
        _draw_defense_panel(
            draw, (48, 396, 1152, 554),
            "HOW TO BREAK THIS CHAIN", diagram.defense_banner, steps,
            font_hdr, font_node_sub, font_step, horizontal=True
        )

    elif layout == "blast_radius":
        # Left radial hub -> 3 impact spokes; Right Containment Panel
        draw.rounded_rectangle((48, 138, 756, 554), radius=12, fill=(13, 19, 34), outline=(51, 65, 85), width=1)
        hub_box = (66, 258, 308, 444)
        _draw_node_card(draw, hub_box, nodes[0], font_pill, font_node_title, font_node_sub)
        spoke_ys = [(154, 272), (288, 406), (422, 540)]
        for idx, (sy1, sy2) in enumerate(spoke_ys):
            sbox = (480, sy1, 738, sy2)
            _draw_node_card(draw, sbox, nodes[idx + 1], font_pill, font_node_title, font_node_sub, compact_horizontal=True)
            mid_y = (sy1 + sy2) // 2
            _draw_arrow_line(draw, hub_box[2] + 4, 351, sbox[0] - 4, mid_y, (244, 63, 94))
            _draw_edge_pill(
                draw, (hub_box[2] + sbox[0]) // 2, (351 + mid_y) // 2,
                edges[idx], font_edge, (24, 18, 36), (254, 205, 211), (244, 63, 94)
            )
        _draw_defense_panel(
            draw, (780, 138, 1152, 554),
            "CONTAINMENT & FIX", diagram.defense_banner, steps,
            font_hdr, font_node_sub, font_step, horizontal=False
        )

    elif layout == "stack_xray":
        # Left 4 stacked architectural layers + Right Hardening Panel
        layer_ys = [(138, 224), (248, 334), (358, 444), (468, 554)]
        for idx, (ly1, ly2) in enumerate(layer_ys):
            _draw_node_card(
                draw, (48, ly1, 756, ly2), nodes[idx],
                font_pill, font_node_title, font_node_sub, compact_horizontal=True
            )
            style = ROLE_STYLES.get((nodes[idx].role or "target").lower().strip(), ROLE_STYLES["target"])
            badge_txt = "BREACH POINT" if nodes[idx].role in ("threat", "impact") else style["tag"]
            draw.rounded_rectangle((624, ly1 + 14, 742, ly1 + 38), radius=5, fill=style["icon_bg"])
            draw.text((683, ly1 + 26), badge_txt, font=font_pill, fill=style["icon_fg"], anchor="mm")
            if idx < 3:
                ny1 = layer_ys[idx + 1][0]
                _draw_arrow_line(draw, 402, ly2 + 2, 402, ny1 - 2, theme["accent"])
                _draw_edge_pill(
                    draw, 510, (ly2 + ny1) // 2, edges[idx], font_edge,
                    (15, 23, 42), (248, 250, 252), theme["accent"]
                )
        _draw_defense_panel(
            draw, (780, 138, 1152, 554),
            "LAYER HARDENING PLAN", diagram.defense_banner, steps,
            font_hdr, font_node_sub, font_step, horizontal=False
        )

    elif layout == "dual_reality":
        # Top Strip: Vulnerable Reality | Bottom Strip: Hardened Reality
        draw.rounded_rectangle((48, 138, 1152, 334), radius=12, fill=(24, 16, 32), outline=(239, 68, 68), width=2)
        draw.rounded_rectangle((66, 150, 346, 178), radius=5, fill=(127, 29, 29))
        draw.text((206, 164), "REALITY: UNGUARDED ATTACK FLOW", font=font_pill, fill=(254, 226, 226), anchor="mm")
        top_xs = [(66, 354), (456, 744), (846, 1134)]
        for idx, (x1, x2) in enumerate(top_xs):
            _draw_node_card(draw, (x1, 192, x2, 316), nodes[idx], font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        for idx in range(2):
            x2 = top_xs[idx][1]
            nx1 = top_xs[idx + 1][0]
            _draw_arrow_line(draw, x2 + 4, 254, nx1 - 4, 254, (239, 68, 68))
            _draw_edge_pill(draw, (x2 + nx1) // 2, 224, edges[idx], font_edge, (34, 20, 36), (254, 202, 202), (239, 68, 68))

        draw.rounded_rectangle((48, 356, 1152, 554), radius=12, fill=(13, 29, 42), outline=(16, 185, 129), width=2)
        draw.rounded_rectangle((66, 368, 356, 396), radius=5, fill=(6, 95, 70))
        draw.text((211, 382), "DEFENSE: PROTECTED ARCHITECTURE", font=font_pill, fill=(209, 250, 229), anchor="mm")
        _draw_node_card(draw, (66, 412, 354, 536), nodes[0], font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        gate_node = DiagramNode(
            label="Security Shield Gate",
            sublabel=f"{steps[0]} + {steps[1]}",
            icon="shield",
            role="defense",
        )
        _draw_node_card(draw, (456, 412, 744, 536), gate_node, font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        safe_node = DiagramNode(
            label="Attack Blocked",
            sublabel=steps[2] if len(steps) > 2 else "Protected production state.",
            icon="lock",
            role="defense",
        )
        _draw_node_card(draw, (846, 412, 1134, 536), safe_node, font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        _draw_arrow_line(draw, 358, 474, 452, 474, (16, 185, 129))
        _draw_edge_pill(draw, 405, 444, "enforces", font_edge, (13, 29, 42), (167, 243, 208), (16, 185, 129))
        _draw_arrow_line(draw, 748, 474, 842, 474, (16, 185, 129))
        _draw_edge_pill(draw, 795, 444, "verified safe", font_edge, (13, 29, 42), (167, 243, 208), (16, 185, 129))

    else:  # reverse_takeover
        draw.rounded_rectangle((48, 138, 756, 554), radius=12, fill=(13, 19, 34), outline=(51, 65, 85), width=1)
        top_box = (232, 154, 572, 266)
        bl_box = (66, 408, 386, 534)
        br_box = (418, 408, 738, 534)
        _draw_node_card(draw, top_box, nodes[0], font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        _draw_node_card(draw, bl_box, nodes[1], font_pill, font_node_title, font_node_sub, compact_horizontal=True)
        _draw_node_card(draw, br_box, nodes[2], font_pill, font_node_title, font_node_sub, compact_horizontal=True)

        _draw_arrow_line(draw, 320, 270, 226, 404, (244, 63, 94), bidirectional=True)
        _draw_edge_pill(draw, 220, 336, edges[0], font_edge, (24, 18, 36), (254, 205, 211), (244, 63, 94))
        _draw_arrow_line(draw, 390, 471, 414, 471, theme["accent"], bidirectional=True)
        _draw_arrow_line(draw, 484, 270, 578, 404, (16, 185, 129), bidirectional=True)
        _draw_edge_pill(draw, 584, 336, edges[1], font_edge, (13, 29, 42), (167, 243, 208), (16, 185, 129))
        _draw_edge_pill(draw, 402, 384, edges[2], font_edge, (15, 23, 42), (248, 250, 252), theme["accent"])

        _draw_defense_panel(
            draw, (780, 138, 1152, 554),
            "BREAK & RECOVER", diagram.defense_banner, steps,
            font_hdr, font_node_sub, font_step, horizontal=False
        )

    # Bottom branding & topic tags
    draw.line([(48, 574), (1152, 574)], fill=(30, 41, 59), width=2)
    draw.text((48, 588), "securewithsiva.website", font=font_footer, fill=theme["accent"])
    fitted_tags: list[str] = []
    for t in tags or ["CyberSecurity"]:
        candidate = f"#{t}"
        joined = "  •  ".join([*fitted_tags, candidate])
        if len(joined) <= 48 or not fitted_tags:
            fitted_tags.append(candidate)
        else:
            break
    draw.text((1152, 598), "  •  ".join(fitted_tags), font=font_footer, fill=(148, 163, 184), anchor="rm")

    img.save(output_path, format="PNG", optimize=True)


def write_hugo_post(
    post_dir: Path,
    post: GeneratedPost,
    now_utc: dt.datetime,
    ai_image_used: bool,
    slot: int = 1,
) -> Path:
    """Write index.md with safe YAML frontmatter inside post_dir."""
    post_dir.mkdir(parents=True, exist_ok=True)
    iso_now = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    slot_info = SLOT_CATEGORIES.get(slot, SLOT_CATEGORIES[1])

    tags = list(dict.fromkeys(["CyberSecurity", *[t.strip() for t in post.tags if t.strip()]]))[:6]
    categories = list(dict.fromkeys([c.strip() for c in post.categories if c.strip()]))[:3] or ["CyberSecurity"]

    credit_label = "SecureWithSiva AI" if ai_image_used else "SecureWithSiva"
    frontmatter = {
        "title": post.title.strip(),
        "subtitle": post.subtitle.strip(),
        "summary": post.summary.strip(),
        "slot": slot,
        "slot_category": slot_info["key"],
        "projects": [],
        "date": iso_now,
        "lastmod": iso_now,
        "draft": False,
        "featured": False,
        "backlinks": True,
        "commentable": True,
        "pager": True,
        "show_related": True,
        "image": {
            "caption": f"Image credit: [**{credit_label}**](featured.png)",
            "focal_point": "",
            "placement": 2,
            "preview_only": False,
        },
        "authors": ["admin"],
        "tags": tags,
        "categories": categories,
    }

    yaml_text = yaml.safe_dump(
        frontmatter,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=1000,
    ).strip()

    body = post.body_markdown.strip()
    full_content = f"---\n{yaml_text}\n---\n\n{body}\n"

    index_path = post_dir / "index.md"
    index_path.write_text(full_content, encoding="utf-8")
    return index_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a daily Hugo cybersecurity post.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Path to the Hugo repository root.",
    )
    parser.add_argument(
        "--topic",
        type=str,
        default="",
        help="Optional topic override for manual runs.",
    )
    parser.add_argument(
        "--slot",
        choices=["auto", "1", "2", "3"],
        default="auto",
        help="Daily IST slot: 1 (7:30 AM), 2 (12:30 PM), 3 (5:00 PM), or auto by IST clock.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Generate a post even if this slot already exists for today's IST date.",
    )
    parser.add_argument(
        "--test-local",
        action="store_true",
        help="Test feed fetching and fallback cover banner rendering in a temp directory without calling Gemini.",
    )
    return parser.parse_args()


def _fetch_unified_candidates(repo_root: Path, slot: int) -> list[dict]:
    """Fetch deduplicated, category-aligned candidates using the 15-feed research pool."""
    try:
        from linkedin_db import seed_baseline_database
        from linkedin_research import collect_category_research

        db = seed_baseline_database(repo_root)
        cat_key = SLOT_CATEGORIES[slot]["key"]
        pools = collect_category_research(db)
        items = pools.get(cat_key, [])
        if items:
            return items
    except Exception as exc:
        print(f"[warn] Category research fallback ({exc}); using core CISA/RSS feeds.", file=sys.stderr)
    return fetch_cisa_kev(limit=8) + fetch_rss_feeds()


def main() -> int:
    args = parse_args()
    repo_root: Path = args.repo_root.resolve()
    posts_dir = repo_root / "content" / "post"

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_ist = now_utc.astimezone(IST)
    date_prefix = now_ist.strftime("%Y-%m-%d")
    slot = resolve_slot(args.slot, now_ist)
    slot_info = SLOT_CATEGORIES[slot]

    existing_titles, _, slots_by_date = collect_existing_posts(posts_dir)
    today_slots = slots_by_date.get(date_prefix, set())
    if not args.force and not args.test_local and not args.topic.strip():
        if slot in today_slots:
            print(f"[info] Post for {date_prefix} Slot {slot} ({slot_info['time_ist']}) already exists; skipping (use --force to override).")
            return 0

    print(f"[info] Fetching candidates for Slot {slot} ({slot_info['time_ist']} — {slot_info['label']})...")
    candidates = _fetch_unified_candidates(repo_root, slot)
    print(f"[info] Collected {len(candidates)} candidates; {len(existing_titles)} existing posts indexed.")

    if args.test_local:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            banner_path = Path(tmp) / "featured.png"
            sample_title = candidates[0]["title"] if candidates else FALLBACK_TOPICS[0]
            sample_diagram = VisualDiagram(
                diagram_layout="kill_chain",
                affected_layer="Web Application",
                diagram_title=sample_title[:68],
                theme_accent="cyan",
                nodes=[
                    DiagramNode(label="Attacker Request", sublabel="Crafts malformed payload.", icon="attacker", role="threat"),
                    DiagramNode(label="Edge / Router", sublabel="Forwards unchecked path.", icon="globe", role="target"),
                    DiagramNode(label="App Runtime", sublabel="Parses untrusted input.", icon="code", role="target"),
                    DiagramNode(label="Data Exposure", sublabel="Secrets or host at risk.", icon="database", role="impact"),
                ],
                edge_labels=["sends payload", "bypasses parser", "exposes data"],
                defense_banner="Enforce strict input allowlists at the edge and keep dependencies patched.",
                defense_steps=["Strict URL Allowlist", "Patch Runtime", "Monitor Egress"],
            )
            generate_visual_explainer_cover(
                diagram=sample_diagram,
                tags=["CyberSecurity", "WebSecurity"],
                output_path=banner_path,
            )
            print(f"[ok] Local test succeeded (Slot {slot}). Visual diagram size={banner_path.stat().st_size} bytes")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[error] GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    text_model = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
    image_model = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image").strip()

    client = genai.Client(api_key=api_key)
    prompt = build_prompt(
        candidates=candidates,
        existing_titles=existing_titles,
        topic_override=args.topic.strip() or None,
        today_str=date_prefix,
        slot=slot,
    )

    post = generate_post_content(client=client, text_model=text_model, prompt=prompt)

    slug = sanitize_slug(post.slug, post.title)
    folder_name = f"{date_prefix}-{slug}"
    post_dir = posts_dir / folder_name
    if post_dir.exists():
        suffix = now_ist.strftime("%H%M")
        post_dir = posts_dir / f"{folder_name}-{suffix}"

    post_dir.mkdir(parents=True, exist_ok=True)
    cover_path = post_dir / "featured.png"

    ai_image_used = generate_ai_cover(
        client=client,
        image_model=image_model,
        image_prompt=post.image_prompt,
        output_path=cover_path,
    )
    if not ai_image_used:
        print("[info] Rendering topic-specific visual explainer diagram for featured.png...")
        generate_visual_explainer_cover(
            diagram=post.visual_diagram,
            tags=post.tags,
            output_path=cover_path,
        )

    index_path = write_hugo_post(
        post_dir=post_dir,
        post=post,
        now_utc=now_utc,
        ai_image_used=ai_image_used,
        slot=slot,
    )
    print(f"[ok] Created Slot {slot} post: {index_path}")
    print(f"[ok] Created cover: {cover_path} (ai={ai_image_used})")

    # Keep LinkedIn content history DB synced immediately with this newly generated blog
    try:
        from linkedin_db import seed_baseline_database
        seed_baseline_database(repo_root)
    except Exception as exc:
        print(f"[warn] Could not sync linkedin_content_db.json: {exc}", file=sys.stderr)

    github_output = os.environ.get("GITHUB_OUTPUT", "").strip()
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"post_dir={post_dir}\n")
            fh.write(f"slot={slot}\n")
            fh.write(f"post_title={post.title.strip().replace(chr(10), ' ')}\n")
            fh.write(f"post_url=https://securewithsiva.website/post/{post_dir.name}/\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
