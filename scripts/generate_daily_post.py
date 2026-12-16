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
from pydantic import BaseModel, Field

USER_AGENT = "SecureWithSiva-AutoPoster/1.0 (+https://securewithsiva.website/)"
REQUEST_TIMEOUT = 15

RSS_FEEDS = [
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", 8),
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/", 8),
    ("Krebs on Security", "https://krebsonsecurity.com/feed/", 5),
    ("SANS ISC Diary", "https://isc.sans.edu/rssfeed.xml", 5),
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


class DiagramStep(BaseModel):
    """Single step in the visual threat-vs-defense explanation diagram."""

    step_title: str = Field(
        description="Short 2-4 word step label (max 30 chars), e.g., 'Crafted Request Path'."
    )
    step_detail: str = Field(
        description="Concise 1-sentence explanation of this step (max 70 chars)."
    )


class VisualDiagram(BaseModel):
    """Structured attack-vs-defense visual explanation tailored to the post topic."""

    affected_layer: str = Field(
        description="Short category/layer label (2-3 words), e.g., 'CI/CD Build Pipeline'."
    )
    diagram_title: str = Field(
        description="Clear 5-9 word title explaining what the diagram illustrates."
    )
    theme_accent: str = Field(
        description="One of: crimson, amber, cyan, violet, emerald."
    )
    attack_steps: List[DiagramStep] = Field(
        description="Exactly 3 sequential steps showing how the vulnerability or threat works."
    )
    defense_steps: List[DiagramStep] = Field(
        description="Exactly 3 sequential steps showing how to prevent, detect, or fix it."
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


def collect_existing_posts(posts_dir: Path) -> tuple[list[str], set[str]]:
    """Return existing post titles and folder prefixes from content/post/."""
    titles: list[str] = []
    folders: set[str] = set()
    if not posts_dir.exists():
        return titles, folders

    for entry in sorted(posts_dir.iterdir()):
        if entry.name.startswith("_"):
            continue
        folders.add(entry.name.lower())
        md_file = entry / "index.md" if entry.is_dir() else entry
        if not md_file.is_file() or md_file.suffix.lower() != ".md":
            continue
        try:
            content = md_file.read_text(encoding="utf-8", errors="ignore")
            match = re.match(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
            if match:
                meta = yaml.safe_load(match.group(1)) or {}
                if isinstance(meta, dict) and meta.get("title"):
                    titles.append(str(meta["title"]).strip())
                    continue
        except Exception:
            pass
        titles.append(entry.stem if entry.is_file() else entry.name)
    return titles, folders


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
) -> str:
    """Build the editorial prompt for Gemini."""
    existing_block = "\n".join(f"- {t}" for t in existing_titles[-80:]) or "- (none)"

    if topic_override:
        topic_section = (
            f"USER-REQUESTED TOPIC OVERRIDE:\n{topic_override}\n\n"
            "Use the live trending items below only as supporting context if relevant."
        )
    else:
        topic_section = (
            "Choose the SINGLE most timely, high-impact trending cybersecurity issue affecting "
            "the World Wide Web (e.g., web applications, browsers, APIs, cloud, identity/OAuth, "
            "supply-chain packages, DNS/TLS, ransomware, phishing, or actively exploited CVEs) "
            "from the live candidates below. Do NOT repeat any topic already covered in the "
            "existing posts list."
        )

    candidate_lines = []
    for idx, item in enumerate(candidates[:25], start=1):
        candidate_lines.append(
            f"[{idx}] Source: {item['source']} | Date: {item['published']}\n"
            f"    Title: {item['title']}\n"
            f"    URL: {item['link']}\n"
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
1. **Tone & Audience**: Simple, warm, engaging human tone. Write like a seasoned security engineer explaining a real-world issue over coffee to curious developers, IT folks, and everyday internet users. Avoid dry corporate jargon or robotic filler.
2. **Real-World Impact First**: Start with why this matters to real people, businesses, and everyday web users—paint a clear scenario before diving into mechanics. Never include meta-phrases like "Human Context" or "The Human Context" in headings or prose.
3. **Comprehensive Detail**: Go deep enough to genuinely educate the reader (roughly 1,100–1,600 words), organized with clear, topic-appropriate `###` headings such as:
   - `### Why This Matters` (or an appropriate topic-specific opening heading)
   - `### What Is Happening Under the Hood`
   - `### Practical Walkthrough & Code Examples`
   - `### How to Protect Yourself and Your Team`
   - `### Key Takeaways`
   - `### References`
4. **Code Blocks**: Include 2–3 clear, accurate fenced code blocks (with language tags like `bash`, `python`, `nginx`, `yaml`, or `javascript`) showing how the issue manifests conceptually or how to detect, verify, and harden against it—followed by brief, plain-English explanations. Keep all code strictly defensive, educational, and non-weaponized (no exploit payloads).
5. **Verified References**: In `### References`, cite only real URLs present in the candidate list above (plus `https://securewithsiva.website/`). Do not invent or guess URLs.
6. **Hugo Compatibility**:
   - Do NOT include YAML frontmatter in `body_markdown`.
   - Do NOT start `body_markdown` with an H1 (`# Title`), because Hugo renders the page title from frontmatter.
   - End `body_markdown` with:
     ```
     {{{{% callout note %}}}}
     **Note:** This article is for educational and defensive cybersecurity awareness purposes only. Stay updated at [SecureWithSiva](https://securewithsiva.website/).
     {{{{% /callout %}}}}
     ```
7. **Topic-Specific Visual Explanation (`image_prompt` + `visual_diagram`)**:
   - `image_prompt`: Describe a concrete, visually distinct 16:9 editorial technical illustration that **visually explains this exact topic** to the viewer (e.g., show the actual system flow—browser/bundler pipeline, hardware wallet & signing ledger, CI/CD server & build agents, or IIS web server & firewall shield—with clear visual storytelling, distinct colors, and zero embedded text/letters/logos).
   - `visual_diagram`: Provide an accurate, topic-specific 3-step `attack_steps` flow and 3-step `defense_steps` flow tailored strictly to this article's exact flaw and fix, plus a matching `theme_accent` (`crimson`, `amber`, `cyan`, `violet`, or `emerald`).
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
                except genai_errors.APIError as exc:
                    last_exc = exc
                    if _is_not_found_error(exc):
                        print(
                            f"[warn] Text model {model_name} unavailable ({exc}); trying fallback...",
                            file=sys.stderr,
                        )
                        break
                    if _is_transient_api_error(exc):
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


def _draw_down_arrow(
    draw: ImageDraw.ImageDraw, cx: int, y1: int, y2: int, color: tuple[int, int, int]
) -> None:
    """Draw a crisp vertical connector arrow between diagram step cards."""
    draw.line([(cx, y1), (cx, y2 - 6)], fill=color, width=3)
    draw.polygon([(cx - 6, y2 - 8), (cx + 6, y2 - 8), (cx, y2)], fill=color)


def generate_visual_explainer_cover(
    diagram: VisualDiagram,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a topic-specific 1200x630 Attack vs. Defense visual explainer PNG."""
    width, height = 1200, 630
    theme = VISUAL_THEMES.get(diagram.theme_accent.lower().strip(), VISUAL_THEMES["cyan"])
    img = Image.new("RGB", (width, height), theme["bg_top"])
    draw = ImageDraw.Draw(img)

    # Smooth vertical gradient + subtle technical grid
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

    font_pill = _load_font(17, bold=True)
    font_title = _load_font(31, bold=True)
    font_col_hdr = _load_font(18, bold=True)
    font_step_num = _load_font(18, bold=True)
    font_step_title = _load_font(20, bold=True)
    font_step_desc = _load_font(16, bold=False)
    font_footer = _load_font(17, bold=True)

    # Top accent bar + layer pill + diagram title
    draw.rectangle((0, 0, width, 6), fill=theme["accent"])
    pill_label = (diagram.affected_layer or "WEB SECURITY").upper()[:28]
    pill_w = max(180, len(pill_label) * 11 + 32)
    draw.rounded_rectangle((48, 24, 48 + pill_w, 56), radius=6, fill=theme["pill_bg"])
    draw.text((64, 30), pill_label, font=font_pill, fill=theme["pill_fg"])

    title_lines = textwrap.wrap(diagram.diagram_title, width=62)[:2]
    ty = 66 if len(title_lines) == 1 else 62
    for line in title_lines:
        draw.text((48, ty), line, font=font_title, fill=(248, 250, 252))
        ty += 34

    # Two side-by-side panels: Threat Flow (Left) vs Defense Flow (Right)
    panels = [
        {
            "x1": 48,
            "x2": 574,
            "header": "HOW THE THREAT WORKS",
            "hdr_bg": (127, 29, 29),
            "hdr_fg": (254, 226, 226),
            "panel_bg": (22, 18, 34),
            "panel_border": (153, 27, 27),
            "card_bg": (31, 24, 46),
            "badge_bg": (239, 68, 68),
            "arrow": (248, 113, 113),
            "steps": diagram.attack_steps[:3],
        },
        {
            "x1": 626,
            "x2": 1152,
            "header": "HOW TO DEFEND & MITIGATE",
            "hdr_bg": (6, 95, 70),
            "hdr_fg": (209, 250, 229),
            "panel_bg": (15, 27, 40),
            "panel_border": (15, 118, 110),
            "card_bg": (20, 38, 56),
            "badge_bg": (16, 185, 129),
            "arrow": (52, 211, 153),
            "steps": diagram.defense_steps[:3],
        },
    ]

    # Center shield/VS bridge
    draw.line([(600, 156), (600, 540)], fill=(51, 65, 85), width=2)
    draw.ellipse((582, 330, 618, 366), fill=(15, 23, 42), outline=theme["accent"], width=2)
    draw.text((600, 348), "VS", font=font_pill, fill=theme["accent"], anchor="mm")

    for panel in panels:
        x1, x2 = panel["x1"], panel["x2"]
        draw.rounded_rectangle(
            (x1, 140, x2, 556),
            radius=12,
            fill=panel["panel_bg"],
            outline=panel["panel_border"],
            width=2,
        )
        draw.rounded_rectangle(
            (x1 + 16, 154, x2 - 16, 188),
            radius=6,
            fill=panel["hdr_bg"],
        )
        draw.text((x1 + 30, 161), panel["header"], font=font_col_hdr, fill=panel["hdr_fg"])

        step_y_positions = [202, 320, 438]
        card_h = 94
        cx = (x1 + x2) // 2
        for idx, step in enumerate(panel["steps"]):
            sy = step_y_positions[idx]
            draw.rounded_rectangle(
                (x1 + 18, sy, x2 - 18, sy + card_h),
                radius=8,
                fill=panel["card_bg"],
                outline=(51, 65, 85),
                width=1,
            )
            # Step number circle
            draw.ellipse(
                (x1 + 32, sy + 14, x1 + 64, sy + 46),
                fill=panel["badge_bg"],
            )
            draw.text(
                (x1 + 48, sy + 30),
                str(idx + 1),
                font=font_step_num,
                fill=(255, 255, 255),
                anchor="mm",
            )
            draw.text(
                (x1 + 78, sy + 14),
                step.step_title[:32],
                font=font_step_title,
                fill=(248, 250, 252),
            )
            detail_lines = textwrap.wrap(step.step_detail, width=44)[:2]
            dy = sy + 44
            for dline in detail_lines:
                draw.text((x1 + 78, dy), dline, font=font_step_desc, fill=(203, 213, 225))
                dy += 20

            if idx < len(panel["steps"]) - 1:
                _draw_down_arrow(
                    draw, cx, sy + card_h + 2, step_y_positions[idx + 1] - 2, panel["arrow"]
                )

    # Bottom branding & topic tags (fit whole tags cleanly without mid-tag truncation)
    draw.line([(48, 572), (1152, 572)], fill=(30, 41, 59), width=2)
    draw.text(
        (48, 586),
        "securewithsiva.website",
        font=font_footer,
        fill=theme["accent"],
    )
    fitted_tags: list[str] = []
    for t in tags or ["CyberSecurity"]:
        candidate = f"#{t}"
        joined = "  •  ".join([*fitted_tags, candidate])
        if len(joined) <= 48 or not fitted_tags:
            fitted_tags.append(candidate)
        else:
            break
    tag_text = "  •  ".join(fitted_tags)
    draw.text((1152, 596), tag_text, font=font_footer, fill=(148, 163, 184), anchor="rm")

    img.save(output_path, format="PNG", optimize=True)


def write_hugo_post(
    post_dir: Path,
    post: GeneratedPost,
    now_utc: dt.datetime,
    ai_image_used: bool,
) -> Path:
    """Write index.md with safe YAML frontmatter inside post_dir."""
    post_dir.mkdir(parents=True, exist_ok=True)
    iso_now = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    tags = list(dict.fromkeys(["CyberSecurity", *[t.strip() for t in post.tags if t.strip()]]))[:6]
    categories = list(dict.fromkeys([c.strip() for c in post.categories if c.strip()]))[:3] or ["CyberSecurity"]

    credit_label = "SecureWithSiva AI" if ai_image_used else "SecureWithSiva"
    frontmatter = {
        "title": post.title.strip(),
        "subtitle": post.subtitle.strip(),
        "summary": post.summary.strip(),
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
        "--force",
        action="store_true",
        help="Generate a post even if one already exists for today's UTC date.",
    )
    parser.add_argument(
        "--test-local",
        action="store_true",
        help="Test feed fetching and fallback cover banner rendering in a temp directory without calling Gemini.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root: Path = args.repo_root.resolve()
    posts_dir = repo_root / "content" / "post"

    now_utc = dt.datetime.now(dt.timezone.utc)
    date_prefix = now_utc.strftime("%Y-%m-%d")

    existing_titles, existing_folders = collect_existing_posts(posts_dir)
    if not args.force and not args.test_local and not args.topic.strip():
        if any(folder.startswith(date_prefix) for folder in existing_folders):
            print(f"[info] Post for {date_prefix} already exists; skipping (use --force to override).")
            return 0

    print("[info] Fetching trending cybersecurity feeds...")
    candidates = fetch_cisa_kev(limit=8) + fetch_rss_feeds()
    print(f"[info] Collected {len(candidates)} trending candidates; {len(existing_titles)} existing posts indexed.")

    if args.test_local:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            banner_path = Path(tmp) / "featured.png"
            sample_title = candidates[0]["title"] if candidates else FALLBACK_TOPICS[0]
            sample_diagram = VisualDiagram(
                affected_layer="Web Application",
                diagram_title=sample_title[:68],
                theme_accent="cyan",
                attack_steps=[
                    DiagramStep(step_title="Untrusted Input", step_detail="Attacker crafts malicious request path or payload."),
                    DiagramStep(step_title="Missing Sanitization", step_detail="Server parses input without strict allowlist."),
                    DiagramStep(step_title="Unauthorized Execution", step_detail="Payload compromises app state or data."),
                ],
                defense_steps=[
                    DiagramStep(step_title="Strict Allowlisting", step_detail="Reject unexpected syntax at edge and router."),
                    DiagramStep(step_title="Patch & Isolate", step_detail="Update dependencies and enforce least privilege."),
                    DiagramStep(step_title="Monitor & Alert", step_detail="Detect anomalous outbound or process behavior."),
                ],
            )
            generate_visual_explainer_cover(
                diagram=sample_diagram,
                tags=["CyberSecurity", "WebSecurity"],
                output_path=banner_path,
            )
            print(f"[ok] Local test succeeded. Visual diagram size={banner_path.stat().st_size} bytes")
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
    )

    post = generate_post_content(client=client, text_model=text_model, prompt=prompt)

    slug = sanitize_slug(post.slug, post.title)
    folder_name = f"{date_prefix}-{slug}"
    post_dir = posts_dir / folder_name
    if post_dir.exists():
        suffix = now_utc.strftime("%H%M")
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
    )
    print(f"[ok] Created post: {index_path}")
    print(f"[ok] Created cover: {cover_path} (ai={ai_image_used})")

    github_output = os.environ.get("GITHUB_OUTPUT", "").strip()
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"post_dir={post_dir}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
