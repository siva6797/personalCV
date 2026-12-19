---
title: "How I Built a Fully Automated AI Cybersecurity Blog & Social Distribution Pipeline"
subtitle: "From live threat feeds and custom concept diagrams to GitHub Actions, Netlify auto-deploys, and LinkedIn sharing—without hardcoding a single secret."
summary: "A complete behind-the-scenes walkthrough of how SecureWithSiva automatically discovers trending cybersecurity news, writes educational deep dives with defensive code examples, renders custom concept diagrams, deploys via GitHub Actions and Netlify, and distributes posts to LinkedIn, X, and WhatsApp."
projects: []
date: '2026-12-19T07:36:00Z'
lastmod: '2026-12-19T07:36:00Z'
draft: false
featured: true
backlinks: true
commentable: true
pager: true
show_related: true
image:
  caption: 'Image credit: [**SecureWithSiva**](featured.png)'
  focal_point: ''
  placement: 2
  preview_only: false
authors:
- admin
tags:
- CyberSecurity
- DevSecOps
- GitHubActions
- Automation
- Hugo
- Netlify
categories:
- CyberSecurity
- DevSecOps
---

### Why I Built This Automation

Keeping up with cybersecurity threats is a full-time job on its own. Between evaluating vulnerabilities, securing cloud pipelines, and advising engineering teams, finding time every single day to research breaking incidents, draw architecture diagrams, format Markdown, deploy a static site, and share summaries across social platforms is nearly impossible to sustain manually.

So I asked a simple engineering question: **can we treat daily security awareness just like a modern CI/CD pipeline?**

Over the past week, I designed and shipped an end-to-end, serverless automation for **[SecureWithSiva](https://securewithsiva.website/)** that runs every day on its own—from discovering live global cybersecurity threats all the way to publishing an illustrated blog post and notifying readers on LinkedIn. Here is the complete architecture from start to finish, including every real-world gotcha we solved along the way.

### The End-to-End Architecture

The entire pipeline runs on **GitHub Actions + Python + Hugo + Netlify + Make.com** with zero always-on servers to patch or pay for:

1. **Live Threat Intelligence Discovery:** A scheduled Python script pulls fresh entries from CISA's Known Exploited Vulnerabilities (KEV) catalog, The Hacker News, Dark Reading, Krebs on Security, SANS ISC, and cybersecurity news feeds—then compares them against every existing folder under `content/post/` so no topic is ever repeated.
2. **Structured AI Writing & Retry Resilience:** Using Google's Gemini API (`google-genai`) with strict Pydantic JSON schemas, the script produces a detailed, beginner-friendly technical breakdown with real-world impact, defensive code blocks, and verified reference URLs—backed by exponential backoff retries and automatic model fallbacks for `503` spikes.
3. **Topic-Aligned Concept Diagrams (`featured.png`):** Instead of using repetitive stock graphics, the generator maps each story into one of five architectural layouts (`kill_chain`, `blast_radius`, `stack_xray`, `dual_reality`, or `reverse_takeover`) and renders a crisp `1200×630` PNG diagram with custom vector icons and labeled flow arrows.
4. **Git Commit + Netlify Production Build:** The workflow commits the Hugo page bundle (`index.md` + `featured.png`) to `main` and explicitly calls a **Netlify Build Hook** so the static site rebuilds in ~25 seconds—even when the commit was pushed by `github-actions[bot]`.
5. **Live URL Health Check & Social Distribution:** Once `https://securewithsiva.website/post/<slug>/` returns `HTTP 200` (ensuring OpenGraph `og:image` previews work properly), the distributor script forwards the summary, key takeaways, cover image URL, and live link to **Make.com** (for LinkedIn) and optionally **X** and **WhatsApp**.

### Step-by-Step Code Walkthrough

#### 1. Enforcing Structured Output & YAML Safety

One early failure mode with AI-generated static blogs is malformed frontmatter—especially when a title contains a colon (`: `) that breaks Hugo's YAML parser. Defining a strict Pydantic model and serializing frontmatter with `yaml.safe_dump()` eliminates formatting surprises completely:

```python
import yaml
from pydantic import BaseModel, Field

class GeneratedPost(BaseModel):
    title: str = Field(description="Clear, engaging blog post title.")
    subtitle: str = Field(description="Concise 1-line subtitle.")
    summary: str = Field(description="2-3 sentence SEO and card summary.")
    slug: str = Field(description="Lowercase ASCII kebab-case slug.")
    tags: list[str]
    categories: list[str]
    body_markdown: str

def serialize_frontmatter(post: GeneratedPost, iso_date: str) -> str:
    meta = {
        "title": post.title.strip(),
        "subtitle": post.subtitle.strip(),
        "summary": post.summary.strip(),
        "date": iso_date,
        "draft": False,
        "authors": ["admin"],
        "tags": post.tags[:6],
        "categories": post.categories[:3],
    }
    yaml_block = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{yaml_block}\n---\n\n{post.body_markdown.strip()}\n"
```

*Plain-English explanation:* Requesting structured JSON from the LLM separates metadata from Markdown prose, and `yaml.safe_dump` automatically escapes special characters like colons and quotes before Hugo ever sees the file.

#### 2. Orchestrating the Pipeline in GitHub Actions

Here is the sanitized core of the daily GitHub Actions workflow. Notice that **every credential lives inside GitHub Encrypted Secrets** (`${{ secrets.* }}`), and the workflow explicitly triggers Netlify's build hook right after pushing:

```yaml
name: Daily AI Cybersecurity Post

on:
  schedule:
    - cron: '30 13 * * *'   # Runs daily at 13:30 UTC (7:00 PM IST / 8:30 AM EST)
  workflow_dispatch:        # Allows manual runs anytime

permissions:
  contents: write

jobs:
  generate-and-publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Install dependencies
        run: pip install -r scripts/requirements.txt

      - name: Generate post & concept diagram
        id: generate
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
        run: python scripts/generate_daily_post.py

      - name: Commit and push new post
        id: git_push
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add content/post/
          if ! git diff --cached --quiet; then
            git commit -m "content(post): automated daily cybersecurity brief ($(date -u +%Y-%m-%d))"
            git pull --rebase origin main
            git push origin main
            echo "pushed=true" >> "$GITHUB_OUTPUT"
          fi

      - name: Trigger Netlify production deploy
        if: steps.git_push.outputs.pushed == 'true'
        env:
          NETLIFY_BUILD_HOOK: ${{ secrets.NETLIFY_BUILD_HOOK }}
        run: |
          if [ -n "$NETLIFY_BUILD_HOOK" ]; then
            curl -fsS -X POST -d '{}' "$NETLIFY_BUILD_HOOK"
          fi

      - name: Distribute to social channels
        if: steps.git_push.outputs.pushed == 'true'
        env:
          LINKEDIN_WEBHOOK_URL: ${{ secrets.LINKEDIN_WEBHOOK_URL }}
          POST_DIR: ${{ steps.generate.outputs.post_dir }}
        run: python scripts/distribute_social.py --post-dir "$POST_DIR"
```

*Plain-English explanation:* Two subtle production lessons live in those 50 lines:
1. Commits pushed with GitHub's default `GITHUB_TOKEN` don't automatically wake up external build integrations—calling a **Netlify Build Hook** guarantees your live site rebuilds immediately after every bot commit.
2. Never share a post on LinkedIn the millisecond you push to Git—poll the live URL first!

#### 3. Polling the Live URL Before Triggering Make.com

If you fire a LinkedIn webhook before Netlify finishes building, LinkedIn's crawler caches a `404` and skips your cover image preview card. Waiting cleanly for `HTTP 200` solves that completely:

```python
import time
import requests

def wait_for_live_url(url: str, timeout_seconds: int = 180) -> bool:
    """Wait until Netlify serves the newly published post with HTTP 200."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(15)
    return False
```

*Plain-English explanation:* Once `wait_for_live_url` confirms `200 OK`, the distributor sends a clean JSON payload (`title`, `subtitle`, `summary`, `commentary`, `url`, `image_url`, `tags`) to a **Make.com Custom Webhook**, where a Router fans it out to LinkedIn (and optionally X or WhatsApp).

### Real-World Security & Infrastructure Lessons Learned

Building an automated publishing system as a security engineer meant fixing several subtle pitfalls along the way:

* **Zero Hardcoded Secrets:** API keys, Netlify build hooks, and Make webhook URLs are stored strictly in GitHub Actions Secrets (`secrets.*`)—never in repository files, frontmatter, or workflow logs.
* **Custom Domain DNS Over Masked Forwarding:** Using domain-registrar `<frameset>` masking breaks mobile viewports and returns `404` on `/post/...` deep links. Pointing apex `A` and `www` `CNAME` DNS records directly to Netlify unlocks native mobile responsiveness, free Let's Encrypt TLS, and valid OpenGraph link previews.
* **LibSass Compatibility in Hugo:** Pinned CI Hugo versions (`0.123.3`) use LibSass, which rejects mixed-unit arithmetic inside CSS `clamp()`. Using explicit responsive media-query font sizes keeps desktop, tablet, and mobile builds rock-solid.
* **Resilient AI Fallbacks:** Cloud AI endpoints occasionally return `503 UNAVAILABLE` during peak demand. Exponential backoff plus multi-model fallback ensures one temporary spike doesn't skip a day's post.

### Key Takeaways

- Combining GitHub Actions, Hugo, Netlify Build Hooks, and Make.com creates a zero-server, automated cybersecurity publishing engine.
- Polling the live post URL for `HTTP 200` before firing social webhooks prevents broken `404` previews on LinkedIn.
- Strict Pydantic schemas, `yaml.safe_dump()`, encrypted CI secrets, and direct DNS + TLS keep the automation both reliable and secure.

### References

- [SecureWithSiva — Automated Cybersecurity Blog](https://securewithsiva.website/)
- [GitHub Actions Documentation](https://docs.github.com/en/actions)
- [Hugo Blox Builder Documentation](https://docs.hugoblox.com/)
- [Netlify Build Hooks Documentation](https://docs.netlify.com/configure-builds/build-hooks/)

{{% callout note %}}
**Note:** This article is for educational and defensive cybersecurity awareness purposes only. All configuration examples use placeholder environment variables and contain zero live credentials. Stay updated at [SecureWithSiva](https://securewithsiva.website/).
{{% /callout %}}
