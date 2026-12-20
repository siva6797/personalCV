#!/usr/bin/env python3
"""Multi-Level Quality Assurance (Levels 1-5) and LinkedIn Visual Generator."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import List

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from generate_daily_post import (
    DEFAULT_TEXT_MODELS,
    DiagramNode,
    VISUAL_THEMES,
    VisualDiagram,
    _discover_text_models,
    _draw_arrow_line,
    _draw_defense_panel,
    _draw_edge_pill,
    _draw_icon,
    _draw_node_card,
    _is_not_found_error,
    _is_transient_api_error,
    _load_font,
    _unique_models,
    generate_visual_explainer_cover,
)
from linkedin_db import extract_cves, find_overlap_conflicts

AI_CLICHES = (
    "in today's digital landscape",
    "in an ever-evolving",
    "in the ever-evolving",
    "delve into",
    "buckle up",
    "game-changer",
    "double-edged sword",
    "in conclusion, cybersecurity is",
)

GENERIC_TEMPLATE_PHRASES = (
    "threat / trigger",
    "target layer",
    "security impact",
    "mitigation gate",
    "observed in live advisory.",
    "affected app or config.",
    "risk to data or uptime.",
    "patch & monitor controls.",
    "security teams are tracking a key development today:",
    "highlights why continuous patching, identity hardening, and monitoring matter.",
)

CATEGORY_BADGES = {
    "trending_cyber_tech": "TRENDING CYBER TECH",
    "vulnerabilities_cve_research": "CVE & THREAT RESEARCH",
    "tools_ai_kali": "CYBER TOOLS & AI",
}

CATEGORY_DEFAULT_HASHTAGS = {
    "trending_cyber_tech": ["#CyberSecurity", "#InfoSec", "#CloudSecurity", "#DevSecOps", "#ZeroTrust"],
    "vulnerabilities_cve_research": ["#CyberSecurity", "#VulnerabilityManagement", "#ThreatIntel", "#AppSec", "#IncidentResponse"],
    "tools_ai_kali": ["#CyberSecurity", "#AISecurity", "#EthicalHacking", "#KaliLinux", "#PenTesting"],
}


def clean_word_fit(text: str, max_chars: int) -> str:
    """Truncate text cleanly on a word boundary without chopping words mid-token."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_chars:
        return clean
    clipped = clean[: max(1, max_chars - 1)].rsplit(" ", 1)[0].rstrip(" ,;:-.")
    return f"{clipped}…" if clipped else clean[:max_chars]


class ReferenceItem(BaseModel):
    title: str = Field(description="Source article or advisory title.")
    url: str = Field(description="Verified source URL from research candidates.")
    published_date: str = Field(description="Publication date string if known.")


class LinkedInPostDraft(BaseModel):
    """Structured LinkedIn post tailored to one of the 3 daily categories."""

    headline: str = Field(description="Concise LinkedIn post headline.")
    opening_hook: str = Field(
        description="90-200 character scroll-stopping opening hook designed to fit above LinkedIn's 'See more' fold."
    )
    main_content: str = Field(
        description="Structured technical explanation in short paragraphs and crisp bullet points."
    )
    practical_recommendations: str = Field(
        description="Actionable engineering/security takeaways plus a brief callout referencing the attached diagram."
    )
    closing_question: str = Field(description="Engaging 1-sentence discussion question ending with '?'.")
    hashtags: List[str] = Field(description="5 focused, high-relevance LinkedIn hashtags tailored to this category.")
    references: List[ReferenceItem] = Field(
        description="1 to 4 verified source references from the research candidates."
    )
    visual_concept: str = Field(
        description="Brief explanation of what the accompanying technical diagram communicates."
    )
    recommended_ist_time: str = Field(description="Recommended IST HH:MM time (e.g., 09:00, 14:00, 19:30).")
    cve_ids: List[str] = Field(description="Exact CVE IDs discussed in this post (empty if none).")
    tool_names: List[str] = Field(description="Specific security tool names discussed (for Category 3).")
    keywords: List[str] = Field(description="6 to 10 core concept keywords for duplicate tracking.")
    visual_diagram: VisualDiagram = Field(
        description="Topic-specific architectural concept diagram."
    )


class QAReviewAI(BaseModel):
    """AI technical & editorial audit output."""

    technical_accuracy_score: int = Field(description="0 to 30 points.")
    research_credibility_score: int = Field(description="0 to 20 points.")
    content_quality_score: int = Field(description="0 to 15 points.")
    critical_issues: List[str] = Field(description="Any factual, CVE, or misleading claim errors.")
    revision_suggestions: List[str] = Field(description="Specific improvements to reach >= 90/100.")


def format_linkedin_body(draft: LinkedInPostDraft, category_key: str = "") -> str:
    """Render a clean, high-reach LinkedIn post under LinkedIn's 3,000-character limit."""
    seen_tags: set[str] = set()
    tags: list[str] = []

    def _add_tag(raw: str) -> None:
        clean = re.sub(r"[^A-Za-z0-9]", "", raw)
        if clean and clean.lower() not in seen_tags and len(tags) < 5:
            seen_tags.add(clean.lower())
            tags.append(f"#{clean}")

    # Prioritize exact CVE hashtag for vulnerability posts to capture high-intent search
    if category_key == "vulnerabilities_cve_research" and draft.cve_ids:
        _add_tag(draft.cve_ids[0])

    for raw in draft.hashtags[:8]:
        _add_tag(raw)

    defaults = CATEGORY_DEFAULT_HASHTAGS.get(
        category_key,
        ["#CyberSecurity", "#InfoSec", "#CloudSecurity", "#DevSecOps", "#ThreatIntel"],
    )
    for fallback in defaults:
        _add_tag(fallback)

    ref_lines = []
    for ref in draft.references[:3]:
        date_tag = f" ({ref.published_date})" if ref.published_date else ""
        ref_lines.append(f"• {ref.title}{date_tag}: {ref.url}")

    body_check = f"{draft.opening_hook} {draft.main_content} {draft.practical_recommendations}".lower()
    rec_text = draft.practical_recommendations.strip()
    if not any(word in body_check for word in ("diagram", "visual", "blueprint", "chart", "below")):
        rec_text = f"{rec_text}\n\nSave the architecture visual below for your team's security checklist."

    sections = [
        draft.opening_hook.strip(),
        draft.main_content.strip(),
        rec_text,
        draft.closing_question.strip(),
    ]
    if ref_lines:
        sections.append("Sources:\n" + "\n".join(ref_lines))
    sections.append(" ".join(tags[:5]))

    full_text = "\n\n".join(s for s in sections if s)
    if len(full_text) <= 2950:
        return full_text

    # Trim main_content gracefully while preserving hook, question, refs, and hashtags
    overhead = len(full_text) - len(draft.main_content.strip())
    max_main = max(400, 2900 - overhead)
    trimmed_main = draft.main_content.strip()[: max_main - 1].rsplit(" ", 1)[0] + "…"
    sections[1] = trimmed_main
    return "\n\n".join(s for s in sections if s)[:2950]


def _init_linkedin_canvas(
    diagram: VisualDiagram,
    right_badge: str,
    default_title: str,
) -> tuple[Image.Image, ImageDraw.ImageDraw, dict, dict]:
    """Initialize branded 1200x627 grid canvas, top pills, and wrapped title."""
    w, h = 1200, 627
    theme = VISUAL_THEMES.get((diagram.theme_accent or "").lower().strip(), VISUAL_THEMES["cyan"])
    img = Image.new("RGB", (w, h), theme["bg_top"])
    draw = ImageDraw.Draw(img)

    for y in range(0, h, 4):
        ratio = y / h
        r = int(theme["bg_top"][0] * (1 - ratio) + theme["bg_bot"][0] * ratio)
        g = int(theme["bg_top"][1] * (1 - ratio) + theme["bg_bot"][1] * ratio)
        b = int(theme["bg_top"][2] * (1 - ratio) + theme["bg_bot"][2] * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b), width=4)
    for x in range(0, w, 60):
        draw.line([(x, 0), (x, h)], fill=theme["grid"], width=1)
    for y in range(0, h, 60):
        draw.line([(0, y), (w, y)], fill=theme["grid"], width=1)

    fonts = {
        "pill": _load_font(15, bold=True),
        "title": _load_font(28, bold=True),
        "hdr": _load_font(17, bold=True),
        "node_title": _load_font(18, bold=True),
        "node_sub": _load_font(14, bold=False),
        "edge": _load_font(12, bold=True),
        "step": _load_font(15, bold=True),
        "footer": _load_font(16, bold=True),
    }

    draw.rectangle((0, 0, w, 6), fill=theme["accent"])
    pill_label = clean_word_fit((diagram.affected_layer or "CYBERSECURITY").upper(), 24)
    pb = draw.textbbox((0, 0), pill_label, font=fonts["pill"])
    pw = (pb[2] - pb[0]) + 28
    draw.rounded_rectangle((48, 22, 48 + pw, 50), radius=6, fill=theme["pill_bg"])
    draw.text((48 + pw // 2, 36), pill_label, font=fonts["pill"], fill=theme["pill_fg"], anchor="mm")

    draw.rounded_rectangle((886, 22, 1152, 50), radius=6, fill=(15, 23, 42), outline=theme["accent"], width=1)
    draw.text((1019, 36), right_badge, font=fonts["pill"], fill=theme["accent"], anchor="mm")

    ty = 64
    fitted_title = clean_word_fit(diagram.diagram_title or default_title, 56)
    for line in textwrap.wrap(fitted_title, width=56)[:2]:
        draw.text((48, ty), line, font=fonts["title"], fill=(248, 250, 252))
        ty += 32

    return img, draw, theme, fonts


def _draw_linkedin_footer(draw: ImageDraw.ImageDraw, theme: dict, tags: list[str], font_footer) -> None:
    """Draw consistent brand & hashtag footer along the bottom edge."""
    draw.line([(48, 572), (1152, 572)], fill=(30, 41, 59), width=2)
    draw.text((48, 586), "securewithsiva.website", font=font_footer, fill=theme["accent"])
    tag_text = "  •  ".join(f"#{re.sub(r'[^A-Za-z0-9]', '', t)}" for t in (tags or ["CyberSecurity"])[:3])
    draw.text((1152, 596), tag_text, font=font_footer, fill=(148, 163, 184), anchor="rm")


def _pad_nodes(diagram: VisualDiagram) -> tuple[list[DiagramNode], list[str]]:
    nodes = list(diagram.nodes[:4])
    defaults = [
        DiagramNode(label="Threat Trigger", sublabel="Entry condition observed.", icon="attacker", role="threat"),
        DiagramNode(label="Target Surface", sublabel="Exposed service or policy.", icon="server", role="target"),
        DiagramNode(label="System Impact", sublabel="Data, token, or availability risk.", icon="key", role="impact"),
        DiagramNode(label="Defense Control", sublabel="Patch & telemetry enforcement.", icon="shield", role="defense"),
    ]
    while len(nodes) < 4:
        nodes.append(defaults[len(nodes)])
    edges = [clean_word_fit(e or "flows", 9) for e in (diagram.edge_labels or [])[:3]]
    while len(edges) < 3:
        edges.append("flows")
    return nodes, edges


def render_tool_blueprint_visual(
    diagram: VisualDiagram,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a dedicated 1200x627 Tool Architecture & Responsible Use Blueprint."""
    img, draw, theme, fonts = _init_linkedin_canvas(diagram, "TOOL & AI BLUEPRINT", "Security Tool Workflow")
    nodes, edges = _pad_nodes(diagram)

    xs = [(48, 268), (344, 564), (640, 860), (936, 1152)]
    for idx, (x1, x2) in enumerate(xs):
        _draw_node_card(draw, (x1, 136, x2, 368), nodes[idx], fonts["pill"], fonts["node_title"], fonts["node_sub"])
    for idx in range(3):
        x2, nx1 = xs[idx][1], xs[idx + 1][0]
        _draw_arrow_line(draw, x2 + 2, 252, nx1 - 2, 252, theme["accent"])
        _draw_edge_pill(draw, (x2 + nx1) // 2, 222, edges[idx], fonts["edge"], (15, 23, 42), (248, 250, 252), theme["accent"])

    steps = list(diagram.defense_steps[:3]) or ["Verify Official Repo", "Run in Authorized Scope", "Validate Findings"]
    _draw_defense_panel(
        draw,
        (48, 394, 1152, 552),
        "RESPONSIBLE USAGE & PRACTICAL DEPLOYMENT",
        diagram.defense_banner,
        steps,
        fonts["hdr"],
        fonts["node_sub"],
        fonts["step"],
        horizontal=True,
    )
    _draw_linkedin_footer(draw, theme, tags, fonts["footer"])
    img.save(output_path, format="PNG", optimize=True)


def _draw_wide_node_card(
    draw: ImageDraw.ImageDraw,
    rect: tuple[int, int, int, int],
    node: DiagramNode,
    font_badge,
    font_title,
    font_sub,
) -> None:
    """Compact landscape node card: icon + title + role pill on top row, full-width sublabel below."""
    x1, y1, x2, y2 = rect
    role_styles = {
        "threat": ((28, 18, 30), (248, 113, 113), (127, 29, 29), (254, 202, 202)),
        "target": ((24, 22, 34), (245, 158, 11), (120, 53, 15), (254, 243, 199)),
        "impact": ((34, 16, 30), (244, 63, 94), (136, 19, 55), (254, 205, 211)),
        "defense": ((10, 30, 36), (16, 185, 129), (6, 95, 70), (209, 250, 229)),
    }
    bg, border, pill_bg, pill_fg = role_styles.get((node.role or "target").lower(), role_styles["target"])
    draw.rounded_rectangle(rect, radius=10, fill=bg, outline=border, width=2)
    _draw_icon(draw, node.icon or "server", x1 + 28, y1 + 26, border)

    role_lbl = (node.role or "STEP").upper()[:10]
    pb = draw.textbbox((0, 0), role_lbl, font=font_badge)
    pw = (pb[2] - pb[0]) + 16
    draw.rounded_rectangle((x2 - 12 - pw, y1 + 12, x2 - 12, y1 + 34), radius=5, fill=pill_bg)
    draw.text((x2 - 12 - pw // 2, y1 + 23), role_lbl, font=font_badge, fill=pill_fg, anchor="mm")

    draw.text((x1 + 54, y1 + 16), clean_word_fit(node.label or "", 28), font=font_title, fill=(248, 250, 252))
    sub_y = y1 + 48
    wrap_cols = max(36, (x2 - x1 - 28) // 8)
    for line in textwrap.wrap(clean_word_fit(node.sublabel or "", 88), width=wrap_cols)[:2]:
        if sub_y + 14 <= y2 - 6:
            draw.text((x1 + 16, sub_y), line, font=font_sub, fill=(203, 213, 225))
            sub_y += 18


def render_dual_reality_visual(
    diagram: VisualDiagram,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a 1200x627 Side-by-Side Exposed vs. Hardened comparison visual."""
    img, draw, theme, fonts = _init_linkedin_canvas(diagram, "EXPOSED VS. HARDENED", "Security Comparison")
    nodes, edges = _pad_nodes(diagram)

    # Left Risk Panel vs Right Defense Panel
    draw.rounded_rectangle((48, 128, 566, 378), radius=12, fill=(30, 12, 22), outline=(239, 68, 68), width=2)
    draw.text((70, 142), "BEFORE: EXPOSED RISK PATH", font=fonts["pill"], fill=(248, 113, 113))
    draw.rounded_rectangle((634, 128, 1152, 378), radius=12, fill=(8, 34, 34), outline=(16, 185, 129), width=2)
    draw.text((656, 142), "AFTER: CONTROLLED HARDENING", font=fonts["pill"], fill=(52, 211, 153))

    boxes = [
        ((66, 170, 548, 264), nodes[0]),
        ((66, 274, 548, 368), nodes[1]),
        ((652, 170, 1134, 264), nodes[2]),
        ((652, 274, 1134, 368), nodes[3]),
    ]
    for rect, node in boxes:
        _draw_wide_node_card(draw, rect, node, fonts["edge"], fonts["node_title"], fonts["node_sub"])

    _draw_arrow_line(draw, 568, 252, 632, 252, theme["accent"])
    _draw_edge_pill(draw, 600, 224, edges[1] or "mitigate", fonts["edge"], (15, 23, 42), (248, 250, 252), theme["accent"])

    steps = list(diagram.defense_steps[:3]) or ["Confirm Exposure", "Apply Hardening", "Validate Logs"]
    _draw_defense_panel(
        draw,
        (48, 396, 1152, 554),
        "SECURITY CONTROL CHECKLIST",
        diagram.defense_banner,
        steps,
        fonts["hdr"],
        fonts["node_sub"],
        fonts["step"],
        horizontal=True,
    )
    _draw_linkedin_footer(draw, theme, tags, fonts["footer"])
    img.save(output_path, format="PNG", optimize=True)


def render_matrix_xray_visual(
    diagram: VisualDiagram,
    tags: list[str],
    output_path: Path,
) -> None:
    """Render a 1200x627 2x2 Threat & Blast-Radius X-Ray Grid."""
    img, draw, theme, fonts = _init_linkedin_canvas(diagram, "ARCHITECTURE X-RAY", "Threat & Blast Radius")
    nodes, edges = _pad_nodes(diagram)

    quads = [
        (48, 128, 564, 246),
        (636, 128, 1152, 246),
        (48, 266, 564, 384),
        (636, 266, 1152, 384),
    ]
    for rect, node in zip(quads, nodes):
        _draw_wide_node_card(draw, rect, node, fonts["edge"], fonts["node_title"], fonts["node_sub"])

    _draw_arrow_line(draw, 566, 187, 634, 187, theme["accent"])
    _draw_edge_pill(draw, 600, 160, edges[0], fonts["edge"], (15, 23, 42), (248, 250, 252), theme["accent"])
    _draw_arrow_line(draw, 566, 325, 634, 325, theme["accent"])
    _draw_edge_pill(draw, 600, 298, edges[2], fonts["edge"], (15, 23, 42), (248, 250, 252), theme["accent"])

    steps = list(diagram.defense_steps[:3]) or ["Audit Scope", "Patch Core Asset", "Enable Telemetry"]
    _draw_defense_panel(
        draw,
        (48, 400, 1152, 554),
        "PRIORITY REMEDIATION SEQUENCE",
        diagram.defense_banner,
        steps,
        fonts["hdr"],
        fonts["node_sub"],
        fonts["step"],
        horizontal=True,
    )
    _draw_linkedin_footer(draw, theme, tags, fonts["footer"])
    img.save(output_path, format="PNG", optimize=True)


def _normalize_visual_diagram(category_key: str, diagram: VisualDiagram) -> VisualDiagram:
    """Keep badge labels, titles, and edge pills crisp so zero glyphs truncate or overlap."""
    default_badge = CATEGORY_BADGES.get(category_key, "CYBERSECURITY")
    raw_layer = (diagram.affected_layer or "").strip()
    affected = default_badge if not raw_layer or len(raw_layer) > 22 else raw_layer.upper()
    cleaned_edges = [clean_word_fit(e or "flows", 9) for e in (diagram.edge_labels or [])[:3]]
    while len(cleaned_edges) < 3:
        cleaned_edges.append("flows")
    return diagram.model_copy(
        update={
            "affected_layer": affected,
            "diagram_title": clean_word_fit(diagram.diagram_title, 54),
            "edge_labels": cleaned_edges,
            "defense_steps": [clean_word_fit(s, 26) for s in (diagram.defense_steps or [])[:3]],
        }
    )


def render_linkedin_visual(
    category_key: str,
    draft: LinkedInPostDraft,
    output_path: Path,
) -> Path:
    """Render a LinkedIn-optimal 1200x627 concept visual across varied layout renderers."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    normalized = _normalize_visual_diagram(category_key, draft.visual_diagram)
    layout = (normalized.diagram_layout or "").lower().strip()
    if category_key == "tools_ai_kali" and layout in ("tool_blueprint", ""):
        render_tool_blueprint_visual(normalized, draft.hashtags, output_path)
    elif layout == "dual_reality":
        render_dual_reality_visual(normalized, draft.hashtags, output_path)
    elif layout in ("blast_radius", "stack_xray"):
        render_matrix_xray_visual(normalized, draft.hashtags, output_path)
    else:
        generate_visual_explainer_cover(normalized, draft.hashtags, output_path)

    # Normalize to LinkedIn's standard 1200x627 landscape dimensions
    with Image.open(output_path) as im:
        if im.size != (1200, 627):
            resized = im.resize((1200, 627), Image.Resampling.LANCZOS)
            resized.save(output_path, format="PNG", optimize=True)
    return output_path


def _call_qa_reviewer(
    client: genai.Client,
    text_model: str,
    draft: LinkedInPostDraft,
    research_candidates: list[dict],
) -> QAReviewAI:
    """Independent LLM QA pass verifying technical accuracy & editorial quality."""
    source_summary = "\n".join(
        f"- [{c.get('source')}] {c.get('title')} ({c.get('published_date')}) | {c.get('url')} | {c.get('summary')}"
        for c in research_candidates[:15]
    )
    prompt = f"""Act as a strict Cybersecurity Technical Reviewer and LinkedIn Content Quality Architect.
Audit the LinkedIn post draft below ONLY against the verified research sources provided.

DRAFT:
Headline: {draft.headline}
Hook: {draft.opening_hook}
Main Content: {draft.main_content}
Recommendations: {draft.practical_recommendations}
Closing Question: {draft.closing_question}
CVEs Cited: {draft.cve_ids}
Tools Cited: {draft.tool_names}
References: {[r.model_dump() for r in draft.references]}
Visual Concept: {draft.visual_concept}
Diagram Title: {draft.visual_diagram.diagram_title}
Diagram Nodes: {[n.model_dump() for n in draft.visual_diagram.nodes]}

VERIFIED RESEARCH SOURCES:
{source_summary}

Score strictly:
- technical_accuracy_score (0..30): Deduct heavily if any CVE, affected product, severity, or mitigation is unverified or inaccurate.
- research_credibility_score (0..20): Deduct if claims lack authoritative source backing or cite wrong URLs.
- content_quality_score (0..15): Evaluate natural human tone, crisp hook, short paragraphs, practical insights, zero AI fluff.
List any critical_issues (empty if none) and concrete revision_suggestions if anything can be sharpened."""

    for model_name in _unique_models(text_model, DEFAULT_TEXT_MODELS):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=QAReviewAI,
                    temperature=0.2,
                ),
            )
            if resp.parsed is not None:
                return resp.parsed
            return QAReviewAI.model_validate_json(resp.text)
        except genai_errors.APIError as exc:
            if _is_not_found_error(exc) or _is_transient_api_error(exc):
                continue
            raise
    return QAReviewAI(
        technical_accuracy_score=24,
        research_credibility_score=16,
        content_quality_score=12,
        critical_issues=[],
        revision_suggestions=["AI QA reviewer fallback used."],
    )


def evaluate_post_qa(
    category_key: str,
    draft: LinkedInPostDraft,
    image_path: Path,
    research_candidates: list[dict],
    db: dict,
    client: genai.Client | None = None,
    text_model: str = "gemini-3.5-flash-lite",
) -> dict:
    """Execute mandatory Levels 1-5 QA checks and compute score out of 100."""
    blocking_reasons: list[str] = []
    warnings: list[str] = []
    body_text = format_linkedin_body(draft, category_key=category_key)
    lower_body = body_text.lower()

    # Level 1: Technical Accuracy (30 pts) — deterministic CVE grounding + AI review
    allowed_cves = {c.upper() for item in research_candidates for c in item.get("cves", [])}
    cited_cves = set(extract_cves(f"{draft.headline} {body_text} {' '.join(draft.cve_ids)}"))
    unverified_cves = sorted(cited_cves - allowed_cves)
    if unverified_cves and research_candidates:
        blocking_reasons.append(
            f"Level 1 Critical: Cited CVE(s) {unverified_cves} were not present in verified research sources."
        )

    allowed_urls = {item.get("url", "").strip() for item in research_candidates}
    for ref in draft.references:
        if allowed_urls and ref.url.strip() not in allowed_urls and "securewithsiva.website" not in ref.url:
            warnings.append(f"Reference URL not in fetched pool: {ref.url}")

    # Level 2: Originality (20 pts)
    conflicts = find_overlap_conflicts(
        candidate_title=draft.headline,
        candidate_summary=f"{draft.opening_hook} {draft.main_content[:400]}",
        candidate_cves=list(cited_cves),
        candidate_tools=draft.tool_names,
        db=db,
    )
    if conflicts:
        originality_score = 0
        blocking_reasons.append("Level 2 Critical: " + "; ".join(conflicts))
    else:
        originality_score = 20

    # Level 3: LinkedIn Content Quality (15 pts deterministic checks)
    content_deductions = 0
    hook_len = len(draft.opening_hook.strip())
    if hook_len < 25:
        content_deductions += 3
        warnings.append("Level 3: Opening hook is too short.")
    elif hook_len > 220:
        content_deductions += 1
        warnings.append(f"Level 3: Opening hook ({hook_len} chars) exceeds 210-char LinkedIn 'See more' fold.")
    if not draft.closing_question.strip().endswith("?"):
        content_deductions += 2
        warnings.append("Level 3: Closing discussion prompt should end with '?'.")
    if not (5 <= len(draft.hashtags) <= 6):
        content_deductions += 1
        warnings.append(f"Level 3: Prefer 5 focused LinkedIn hashtags (up to 6 max), got {len(draft.hashtags)}.")
    if any(cliche in lower_body for cliche in AI_CLICHES):
        content_deductions += 4
        warnings.append("Level 3: Detected generic AI-style phrasing.")
    if len(draft.references) < 1 and research_candidates:
        content_deductions += 3
        blocking_reasons.append("Level 3/Research Critical: Missing source references.")

    # Level 4: Visual Quality (15 pts)
    visual_score = 15
    if not image_path.is_file() or image_path.stat().st_size < 20000:
        visual_score = 0
        blocking_reasons.append("Level 4 Critical: Generated visual missing or undersized.")
    else:
        with Image.open(image_path) as im:
            if im.size != (1200, 627):
                visual_score -= 4
                warnings.append(f"Level 4: Image dimensions {im.size} != (1200, 627).")
    if len(draft.visual_diagram.nodes) < 3 or not draft.visual_diagram.diagram_title.strip():
        visual_score = max(0, visual_score - 6)
        warnings.append("Level 4: Visual diagram nodes/title incomplete.")

    combined_visual_text = " ".join(
        [
            draft.visual_diagram.diagram_title,
            draft.visual_diagram.defense_banner,
            *(n.label for n in draft.visual_diagram.nodes),
            *(n.sublabel for n in draft.visual_diagram.nodes),
        ]
    ).lower()
    if any(pat in lower_body or pat in combined_visual_text for pat in GENERIC_TEMPLATE_PHRASES):
        visual_score = max(0, visual_score - 8)
        content_deductions += 6
        blocking_reasons.append(
            "Level 3/4 Critical: Generic placeholder text detected instead of topic-specific technical explanation."
        )

    # Combine with Gemini independent reviewer (if client provided)
    ai_qa_executed = False
    if client is not None:
        ai_qa = _call_qa_reviewer(client, text_model, draft, research_candidates)
        ai_qa_executed = True
        tech_score = min(30, max(0, ai_qa.technical_accuracy_score))
        cred_score = min(20, max(0, ai_qa.research_credibility_score))
        editorial_score = min(15, max(0, ai_qa.content_quality_score - content_deductions))
        blocking_reasons.extend(ai_qa.critical_issues)
        warnings.extend(ai_qa.revision_suggestions)
    else:
        tech_score = 0 if unverified_cves else 24
        cred_score = 18 if len(draft.references) >= 2 else (15 if draft.references else 8)
        editorial_score = max(0, 12 - content_deductions)
        warnings.append("Gemini AI QA did not run (GEMINI_API_KEY unavailable); human/AI sign-off still pending.")

    total_score = tech_score + cred_score + originality_score + editorial_score + visual_score
    approved = ai_qa_executed and (total_score >= 90) and (len(blocking_reasons) == 0)

    return {
        "technical_accuracy": tech_score,
        "research_credibility": cred_score,
        "originality": originality_score,
        "content_quality": editorial_score,
        "visual_quality": visual_score,
        "total_score": total_score,
        "threshold": 90,
        "ai_qa_executed": ai_qa_executed,
        "approved": approved,
        "blocking_reasons": blocking_reasons,
        "warnings": warnings,
    }
