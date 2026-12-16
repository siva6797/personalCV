---
title: Two Redis Maintainers' GitHub Accounts Hijacked in Attack Targeting Linux Package-Signing Key
subtitle: How attackers abused compromised maintainer accounts to push secret-dumping workflows across nine Redis repositories.
summary: Attackers hijacked two Redis engineers' GitHub accounts and pushed malicious CI workflows to nine repositories in an attempt to reach Linux package-signing keys—highlighting why developer identity and workflow approvals are frontline infrastructure.
projects: []
date: '2026-12-16T16:40:00Z'
lastmod: '2026-12-16T16:40:00Z'
draft: false
featured: false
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
- SupplyChain
- GitHubSecurity
- DevSecOps
- PackageSigning
categories:
- CyberSecurity
- DevSecOps
---

### Why Everyone Is Talking About This

When millions of Linux servers install or update Redis via `apt` or `yum`, they trust one thing above all else: the cryptographic **package-signing key** that proves the binary really came from Redis and wasn't swapped along the way.

This week, security researchers revealed a chilling supply-chain incident targeting that exact trust anchor. Attackers hijacked the GitHub accounts of two Redis engineers and pushed **secret-dumping CI workflows** into nine Redis repositories—with two of those rogue workflows specifically aimed at the build pipeline holding Redis's **Linux package-signing key**. While no tampered software release has surfaced, the attack shows how a single compromised developer login can put an entire ecosystem's release infrastructure in the crosshairs.

### What Actually Happened Under the Hood

Open-source maintainers often have write permissions across multiple repositories, CI definitions, and release automation pipelines. Rather than trying to exploit Redis's C codebase directly, the attackers targeted the **human identity + CI/CD trust boundary**:

1. **Developer Account Takeover:** Using compromised credentials or hijacked sessions, the attacker gained access to two engineers' GitHub accounts with commit/workflow privileges.
2. **Rogue Workflow Injection:** The attacker pushed modified GitHub Actions workflow files across nine repositories. Because CI runners automatically receive repository secrets when triggered on trusted branches or events, a modified YAML file acts like a remote execution script inside the build environment.
3. **Targeting the Signing Key:** Two of the injected workflows probed the build subsystem responsible for signing Linux packages. If an attacker steals a GPG or package-signing private key, they can sign backdoored packages that every Linux package manager accepts as 100% authentic.

### Practical Walkthrough & Code Examples

How do engineering teams stop a compromised account—or a rogue workflow edit—from quietly accessing production signing keys? Two essential layers are **environment protection rules with independent reviewers** and **automated detection of workflow changes**.

#### 1. Requiring Independent Approval Before Accessing Signing Keys

```yaml
name: Sign Linux Release Packages
on:
  workflow_dispatch:

jobs:
  sign-packages:
    runs-on: ubuntu-latest
    # Bind signing secrets to a protected GitHub Environment
    environment: production-release-signing
    permissions:
      contents: read
      id-token: write

    steps:
      - name: Verify tagged commit signature
        run: git verify-tag "${GITHUB_REF_NAME}"

      - name: Sign release artifacts via isolated HSM / OIDC
        env:
          SIGNING_ENDPOINT: ${{ vars.SIGNING_SERVICE_URL }}
        run: |
          echo "Requesting short-lived OIDC signing token..."
          # Never store long-lived private GPG keys directly in repo secrets
```

*Plain-English explanation:* Storing signing secrets inside a protected **GitHub Environment** configured with **Required Reviewers** (at least 2 independent maintainers, preventing self-approval) ensures a single hijacked account cannot both push a malicious workflow *and* approve the job that reads the signing key.

#### 2. Auditing Recent `.github/workflows/` Modifications Across Repos

```bash
#!/usr/bin/env bash
# Audit any commits touching GitHub Actions workflows in the last 7 days
echo "[*] Checking recent workflow file modifications..."
git log --since="7 days ago" --stat -- ".github/workflows/"

# Check for risky triggers or secret-printing commands inside workflows
grep -rnE "pull_request_target|printenv|env\s*$|base64" .github/workflows/ || \
  echo "[OK] No obvious secret-dumping patterns found."
```

*Plain-English explanation:* Attackers who hijack accounts frequently add or alter files under `.github/workflows/` or use `pull_request_target` / `env` dumps. Running automated alerts whenever `.github/workflows/` changes gives security teams immediate visibility.

### How to Protect Yourself and Your Team

* **Enforce Phishing-Resistant Hardware MFA:** Require FIDO2/WebAuthn security keys (passkeys or YubiKeys) for all repository maintainers—SMS or TOTP codes can be phished via Adversary-in-the-Middle proxies.
* **Lock `.github/workflows/` via `CODEOWNERS` & Branch Protection:** Require pull request reviews from security/platform owners for any edits to CI workflows, and block direct pushes to `main` and release branches.
* **Move Signing Keys Off CI Runners:** Keep package-signing keys inside a cloud KMS or HSM (such as AWS KMS, GCP KMS, or Sigstore) accessed via short-lived OIDC tokens rather than static private keys in repository secrets.
* **Restrict `GITHUB_TOKEN` & Third-Party Actions:** Pin GitHub Actions to full commit SHAs and set default workflow permissions to read-only.

### Key Takeaways

- Attackers hijacked two Redis engineers' GitHub accounts and pushed secret-dumping workflows across nine repositories targeting Linux package-signing infrastructure.
- Protecting source code isn't enough—`.github/workflows/` files and release environments carry the same blast radius as production servers.
- Hardware FIDO2 MFA, multi-reviewer Environment approvals, and KMS/HSM-backed signing prevent one compromised account from exposing release keys.

### References

- [Two Redis Engineers' GitHub Accounts Hijacked in Attack Targeting Linux Package-Signing Key — The Hacker News](https://thehackernews.com/2026/12/two-redis-engineers-github-accounts.html)
- [SecureWithSiva — Daily Cybersecurity Briefs](https://securewithsiva.website/)

{{% callout note %}}
**Note:** This article is for educational and defensive cybersecurity awareness purposes only. Stay updated at [SecureWithSiva](https://securewithsiva.website/).
{{% /callout %}}
