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
            "Detailed visual prompt for a clean 16:9 cybersecurity editorial illustration "
            "with no embedded text, no logos, and no watermarks."
        )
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
7. **Image Prompt**: Describe a clean, modern, high-contrast 16:9 cybersecurity editorial illustration for the chosen topic—zero text, zero letters, zero logos.
"""


DEFAULT_TEXT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
]
DEFAULT_IMAGE_MODELS = [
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


def generate_ai_cover(
    client: genai.Client,
    image_model: str,
    image_prompt: str,
    output_path: Path,
) -> bool:
    """Generate a 1200x630 cover image with Gemini and save as PNG."""
    full_prompt = (
        f"{image_prompt}. Wide 16:9 editorial tech illustration, deep navy and cyan "
        "cybersecurity palette, crisp lighting, minimal composition, strictly no text, "
        "no words, no letters, no watermarks."
    )
    for model_name in _unique_models(image_model, DEFAULT_IMAGE_MODELS):
        try:
            print(f"[info] Trying cover image generation with {model_name}...")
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


def generate_fallback_cover(
    title: str,
    subtitle: str,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a clean 1200x630 cybersecurity cover banner using Pillow."""
    width, height = 1200, 630
    img = Image.new("RGB", (width, height), "#0b1220")
    draw = ImageDraw.Draw(img)

    # Subtle gradient-like horizontal bands and cyber grid lines
    for y in range(0, height, 6):
        blend = int(18 + (y / height) * 14)
        draw.line([(0, y), (width, y)], fill=(11, blend, 34), width=6)

    for x in range(0, width, 60):
        draw.line([(x, 0), (x, height)], fill=(20, 42, 68), width=1)
    for y in range(0, height, 60):
        draw.line([(0, y), (width, y)], fill=(20, 42, 68), width=1)

    # Decorative glowing circuit accents on the right
    draw.ellipse((860, -80, 1280, 340), outline=(14, 165, 233), width=3)
    draw.ellipse((920, -20, 1220, 280), outline=(34, 211, 238), width=2)
    draw.ellipse((980, 40, 1160, 220), outline=(56, 189, 248), width=2)

    # Left accent bar
    draw.rectangle((64, 72, 74, 558), fill=(34, 211, 238))

    font_badge = _load_font(22, bold=True)
    font_title = _load_font(48, bold=True)
    font_sub = _load_font(26, bold=False)
    font_footer = _load_font(22, bold=True)

    badge_text = f"DAILY CYBERSECURITY BRIEF  |  {(tags[0] if tags else 'CyberSecurity').upper()}"
    draw.rounded_rectangle((102, 74, 650, 118), radius=8, fill=(14, 116, 144))
    draw.text((120, 84), badge_text[:44], font=font_badge, fill=(224, 242, 254))

    wrapped_title = textwrap.wrap(title, width=34)[:3]
    y_cursor = 155
    for line in wrapped_title:
        draw.text((102, y_cursor), line, font=font_title, fill=(248, 250, 252))
        y_cursor += 64

    wrapped_sub = textwrap.wrap(subtitle, width=62)[:2]
    y_cursor += 20
    for line in wrapped_sub:
        draw.text((102, y_cursor), line, font=font_sub, fill=(148, 163, 184))
        y_cursor += 38

    draw.line([(102, 505), (1120, 505)], fill=(30, 58, 95), width=2)
    draw.text(
        (102, 524),
        "securewithsiva.website  •  Web Security & Threat Insights",
        font=font_footer,
        fill=(56, 189, 248),
    )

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
            generate_fallback_cover(
                title=sample_title,
                subtitle="Real-world impact, practical code walkthrough, and defense checklist.",
                tags=["CyberSecurity", "WebSecurity"],
                output_path=banner_path,
            )
            print(f"[ok] Local test succeeded. Banner size={banner_path.stat().st_size} bytes")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[error] GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    text_model = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
    image_model = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-lite-image").strip()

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
        print("[info] Using Pillow cyber-banner fallback for featured.png...")
        generate_fallback_cover(
            title=post.title,
            subtitle=post.subtitle,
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
