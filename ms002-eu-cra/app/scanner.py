"""EU CRA Annex I readiness scanner for public GitHub repositories.

Inspects repository *artifacts* via GitHub's public REST API (3-6 calls per scan)
and maps them to checks tied to Regulation (EU) 2024/2847 Annex I clauses and
Article 14 (24h ENISA early warning). It is a readiness indicator, not a legal
compliance assessment.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

GITHUB_API = "https://api.github.com"
SAMPLE_REPO = "ossf/scorecard"
USER_AGENT = "ms002-eu-cra-readiness-scanner"

REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")


class ScanError(Exception):
    def __init__(self, status: int, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


def parse_repo(value: str) -> tuple[str, str]:
    """Accept owner/repo, github.com URLs, git@ URLs, with or without .git / paths."""
    s = (value or "").strip()
    if not s:
        raise ScanError(400, "Please enter a GitHub repository (owner/repo or URL).")
    s = re.sub(r"^git@github\.com:", "", s, flags=re.I)
    s = re.sub(r"^(https?://)?(www\.)?github\.com/", "", s, flags=re.I)
    s = s.split("?")[0].split("#")[0].strip("/")
    parts = [p for p in s.split("/") if p]
    if len(parts) < 2:
        raise ScanError(400, "Could not read a repository. Use the form owner/repo or a github.com URL.")
    owner, repo = parts[0], parts[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    slug = f"{owner}/{repo}"
    if not REPO_RE.match(slug) or repo in (".", ".."):
        raise ScanError(400, "Invalid repository name. Use the form owner/repo or a github.com URL.")
    return owner, repo


# ---------------------------------------------------------------- check table
CHECKS: list[dict[str, Any]] = [
    {"id": "vuln_disclosure_policy", "title": "Vulnerability disclosure policy (SECURITY.md)", "weight": 14,
     "clauses": ["Annex I Part II (5)", "Annex I Part II (6)"],
     "why": "Manufacturers must put in place and enforce a coordinated vulnerability disclosure policy and publish a contact address for reporting vulnerabilities."},
    {"id": "reporting_contact", "title": "Vulnerability reporting contact / channel", "weight": 8,
     "clauses": ["Annex I Part II (6)", "Art. 14(1)-(2) (24h ENISA early warning)"],
     "why": "A reachable reporting channel is the intake path for actively exploited vulnerabilities, which must be reported with an early warning within 24 hours of becoming aware."},
    {"id": "dependency_manifest", "title": "Dependency manifest", "weight": 8,
     "clauses": ["Annex I Part II (1)"],
     "why": "Identifying and documenting components starts from a declared dependency manifest."},
    {"id": "lockfile", "title": "Pinned / locked dependency versions", "weight": 7,
     "clauses": ["Annex I Part II (1)"],
     "why": "Locked versions make the component inventory reproducible and verifiable."},
    {"id": "sbom", "title": "Machine-readable SBOM (CycloneDX / SPDX)", "weight": 16,
     "clauses": ["Annex I Part II (1)"],
     "why": "Annex I Part II (1) requires an SBOM in a commonly used, machine-readable format covering at least top-level dependencies."},
    {"id": "dependency_updates", "title": "Automated dependency updates (Dependabot / Renovate)", "weight": 10,
     "clauses": ["Annex I Part II (2)"],
     "why": "Vulnerabilities must be addressed and remediated without delay, including by providing security updates."},
    {"id": "ci_security", "title": "Automated security testing in CI (CodeQL, Trivy, Semgrep, Scorecard, OSV...)", "weight": 12,
     "clauses": ["Annex I Part II (3)", "Annex I Part I (2)(a)"],
     "why": "Effective and regular tests and reviews of product security are required; products must be placed on the market without known exploitable vulnerabilities."},
    {"id": "license", "title": "Licence file", "weight": 5,
     "clauses": ["Annex VII (technical documentation - product identification)"],
     "why": "Technical documentation identifies the product and its components, including third-party/open-source components and their licences."},
    {"id": "release_hygiene", "title": "Versioned releases / tags", "weight": 10,
     "clauses": ["Annex I Part II (7)", "Annex I Part II (8)", "Annex I Part I (2)(c)"],
     "why": "Security updates must be securely distributed and disseminated without delay; versioned releases make this traceable."},
    {"id": "changelog", "title": "Changelog / release notes", "weight": 10,
     "clauses": ["Annex I Part II (4)", "Annex I Part II (8)"],
     "why": "Fixed vulnerabilities must be publicly disclosed with advisory information on remediation once an update is available."},
]
assert sum(c["weight"] for c in CHECKS) == 100

MANIFESTS = {
    "package.json", "requirements.txt", "pyproject.toml", "setup.py", "pipfile", "go.mod",
    "cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json",
    "packages.config", "pubspec.yaml", "mix.exs", "package.swift", "conanfile.txt", "conanfile.py",
    "vcpkg.json", "environment.yml",
}
LOCKFILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock", "poetry.lock",
    "pipfile.lock", "uv.lock", "pdm.lock", "go.sum", "cargo.lock", "gemfile.lock",
    "composer.lock", "packages.lock.json", "pubspec.lock", "mix.lock", "package.resolved",
    "conan.lock", "gradle.lockfile", "requirements.lock",
}
UPDATE_CONFIGS = {
    ".github/dependabot.yml", ".github/dependabot.yaml", "renovate.json", "renovate.json5",
    ".renovaterc", ".renovaterc.json", ".github/renovate.json", ".github/renovate.json5",
    ".renovaterc.json5", ".gitlab/renovate.json",
}
SECURITY_TOOLS = [
    "codeql", "github/codeql-action", "trivy", "aquasecurity/trivy-action", "semgrep",
    "ossf/scorecard-action", "scorecard-action", "osv-scanner", "google/osv-scanner-action",
    "dependency-review-action", "snyk", "grype", "anchore", "bandit", "gosec", "npm audit",
    "pip-audit", "cargo-audit", "cargo audit", "gitleaks", "trufflehog", "sonarqube", "sonarcloud",
    "checkov", "syft", "cyclonedx",
]
SBOM_NAME_RE = re.compile(
    r"(^|/)([^/]*(sbom|cyclonedx|bom\.cdx)[^/]*\.(json|xml)|bom\.(json|xml)|[^/]*\.cdx\.(json|xml)|[^/]*\.spdx(\.json|\.yml|\.yaml|\.rdf|\.tv)?|spdx[^/]*\.(json|xml|yml|yaml))$",
    re.I,
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CONTACT_HINT_RE = re.compile(
    r"(security advis|private vulnerability|report(ing)? (a |security )?vulnerab|contact|disclose|disclosure|"
    r"https?://[^\s)]*(security|advisor|report|hackerone|bugcrowd|huntr|gitlab)[^\s)]*|security\.txt|pgp|gpg)",
    re.I,
)
ENISA_HINT_RE = re.compile(r"(enisa|24[- ]hour|24h|actively exploited|incident response|response time|acknowledg|within \d+ (hours|days|business days))", re.I)


def _basename(p: str) -> str:
    return p.rsplit("/", 1)[-1].lower()


IGNORED_DIR_RE = re.compile(r"(^|/)(testdata|test|tests|__tests__|fixtures?|vendor|node_modules|third_party|examples?|samples?|e2e)(/|$)", re.I)


def _depth(p: str) -> int:
    return p.count("/")


# ---------------------------------------------------------------- GitHub client
class GitHub:
    def __init__(self, client: httpx.AsyncClient, token: str | None = None):
        self.client = client
        self.token = token if token is not None else (os.environ.get("GITHUB_TOKEN") or None)
        self.calls = 0
        self.rate_remaining: int | None = None

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT,
             "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    async def get(self, path: str, params: dict | None = None, ok404: bool = False) -> Any:
        self.calls += 1
        try:
            r = await self.client.get(GITHUB_API + path, params=params, headers=self._headers(), timeout=15)
        except httpx.HTTPError as e:
            raise ScanError(502, f"Could not reach GitHub ({type(e).__name__}). Please try again shortly.")
        rem = r.headers.get("x-ratelimit-remaining")
        if rem is not None and rem.isdigit():
            self.rate_remaining = int(rem)
        if r.status_code == 404:
            if ok404:
                return None
            raise ScanError(404, "Repository not found. Only public repositories can be scanned; check the owner/repo spelling.")
        if r.status_code in (403, 429):
            reset = r.headers.get("x-ratelimit-reset")
            retry = r.headers.get("retry-after")
            wait = None
            if retry and retry.isdigit():
                wait = int(retry)
            elif reset and reset.isdigit():
                wait = max(0, int(reset) - int(time.time()))
            if rem == "0" or r.status_code == 429 or "rate limit" in r.text.lower():
                mins = f" Try again in about {max(1, round(wait / 60))} minute(s)." if wait is not None else " Please try again later."
                hint = "" if self.token else " (The server is using GitHub's anonymous limit of 60 requests/hour.)"
                raise ScanError(429, "GitHub API rate limit reached." + mins + hint, wait)
            raise ScanError(403, "GitHub refused access to this repository.")
        if r.status_code == 451:
            raise ScanError(451, "This repository is unavailable for legal reasons.")
        if r.status_code == 409:  # empty repository
            return None
        if r.status_code >= 400:
            raise ScanError(502, f"GitHub returned an unexpected error ({r.status_code}).")
        return r.json()


# ---------------------------------------------------------------- inspection
async def gather(gh: GitHub, owner: str, repo: str) -> dict[str, Any]:
    meta = await gh.get(f"/repos/{owner}/{repo}")
    if meta.get("private"):
        raise ScanError(404, "Only public repositories can be scanned.")
    full = meta.get("full_name") or f"{owner}/{repo}"
    branch = meta.get("default_branch") or "main"
    tree_resp, releases, tags = await asyncio.gather(
        gh.get(f"/repos/{full}/git/trees/{branch}", params={"recursive": "1"}, ok404=True),
        gh.get(f"/repos/{full}/releases", params={"per_page": "10"}, ok404=True),
        gh.get(f"/repos/{full}/tags", params={"per_page": "10"}, ok404=True),
    )
    tree = (tree_resp or {}).get("tree", []) or []
    paths = [t["path"] for t in tree if t.get("type") == "blob"]
    shas = {t["path"]: t.get("sha") for t in tree if t.get("type") == "blob"}

    async def content(path: str) -> str:
        """Read a file via raw.githubusercontent.com (not counted against the REST API rate limit),
        falling back to the Git Blobs API."""
        from urllib.parse import quote
        try:
            rr = await gh.client.get(
                f"https://raw.githubusercontent.com/{full}/{quote(branch)}/{quote(path)}",
                headers={"User-Agent": USER_AGENT}, timeout=15, follow_redirects=True)
            if rr.status_code == 200:
                return rr.text[:200_000]
        except httpx.HTTPError:
            pass
        sha = shas.get(path)
        data = await gh.get(f"/repos/{full}/git/blobs/{sha}", ok404=True) if sha else \
            await gh.get(f"/repos/{full}/contents/{path}", params={"ref": branch}, ok404=True)
        if not data or not isinstance(data, dict):
            return ""
        if data.get("encoding") == "base64" and data.get("content"):
            try:
                return base64.b64decode(data["content"]).decode("utf-8", "replace")[:200_000]
            except Exception:
                return ""
        return ""

    # SECURITY.md (root, .github/, docs/); fall back to org-level default via community profile
    sec_candidates = sorted(
        [p for p in paths if _basename(p) in ("security.md", "security.rst", "security.txt", "security")
         and (_depth(p) == 0 or p.lower().startswith((".github/", "docs/")))],
        key=_depth)
    sec_path = sec_candidates[0] if sec_candidates else None
    sec_text = ""
    if sec_candidates:
        sec_text = await content(sec_candidates[0])
    else:
        community = await gh.get(f"/repos/{full}/community/profile", ok404=True)
        csec = ((community or {}).get("files") or {}).get("security") if isinstance(community, dict) else None
        if csec and csec.get("url"):
            sec_path = csec.get("html_url") or "SECURITY.md (org-level default)"
            blob = await gh.get(csec["url"].replace(GITHUB_API, ""), ok404=True)
            if isinstance(blob, dict) and blob.get("encoding") == "base64" and blob.get("content"):
                try:
                    sec_text = base64.b64decode(blob["content"]).decode("utf-8", "replace")
                except Exception:
                    sec_text = ""

    # Workflow files: read up to 6 (security-named first) to detect security tools by content
    wf = sorted([p for p in paths if p.lower().startswith(".github/workflows/") and p.lower().endswith((".yml", ".yaml"))],
                key=lambda p: (0 if re.search(r"(secur|codeql|scan|scorecard|trivy|semgrep|osv|dep|sbom|audit)", p, re.I) else 1, p))
    wf_texts = {}
    if wf:
        results = await asyncio.gather(*[content(p) for p in wf[:6]])
        wf_texts = dict(zip(wf[:6], results))

    return {
        "meta": meta, "full_name": full, "branch": branch, "paths": paths,
        "truncated": bool((tree_resp or {}).get("truncated")),
        "releases": releases or [], "tags": tags or [],
        "security_path": sec_path, "security_text": sec_text,
        "workflows": wf, "workflow_texts": wf_texts,
        "api_calls": gh.calls, "rate_remaining": gh.rate_remaining,
        "authenticated": bool(gh.token),
    }


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def evaluate(ev: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    paths: list[str] = ev["paths"]
    lower = {p.lower(): p for p in paths}
    meta = ev["meta"]
    res: dict[str, dict[str, Any]] = {}

    def put(cid: str, status: str, frac: float, evidence: list[str], fix: str):
        res[cid] = {"status": status, "fraction": frac, "evidence": evidence, "fix": fix}

    # 1 SECURITY.md
    sp = ev.get("security_path")
    sec_text = ev.get("security_text") or ""
    if sp:
        put("vuln_disclosure_policy", "pass", 1.0, [f"Found {sp}"], "")
    else:
        put("vuln_disclosure_policy", "fail", 0.0, ["No SECURITY.md in repo root, .github/ or docs/ (and no org-level default)"],
            "Add a SECURITY.md describing your coordinated vulnerability disclosure policy, scope, response expectations and contact.")

    # 2 reporting contact / 24h readiness
    contact_ev = []
    has_contact = False
    if EMAIL_RE.search(sec_text):
        has_contact = True
        contact_ev.append("Contact email listed in SECURITY.md")
    if CONTACT_HINT_RE.search(sec_text):
        has_contact = True
        contact_ev.append("Reporting channel / disclosure instructions described in SECURITY.md")
    if any(_basename(p) == "security.txt" or p.lower() == ".well-known/security.txt" for p in paths):
        has_contact = True
        contact_ev.append("security.txt present")
    enisa = bool(ENISA_HINT_RE.search(sec_text))
    if enisa:
        contact_ev.append("Response-time / incident-handling language found (supports 24h ENISA early-warning readiness)")
    if has_contact and enisa:
        put("reporting_contact", "pass", 1.0, contact_ev, "")
    elif has_contact or sp:
        put("reporting_contact", "partial", 0.5 if has_contact else 0.25, contact_ev or ["SECURITY.md present but no explicit contact or response timeline found"],
            "State a clear reporting contact and commit to acknowledging/triaging reports quickly; document who files ENISA early warnings within 24h of awareness of an actively exploited vulnerability (Art. 14).")
    else:
        put("reporting_contact", "fail", 0.0, ["No reporting contact or channel found"],
            "Publish a vulnerability reporting contact (email, private advisory form or security.txt) and a 24h-capable incident response process.")

    # 3 manifests
    manifests = sorted({lower[p] for p in lower if _basename(p) in MANIFESTS and _depth(p) <= 3 and not IGNORED_DIR_RE.search(p)})
    csproj = [p for p in paths if p.lower().endswith((".csproj", ".fsproj")) and not IGNORED_DIR_RE.search(p)]
    manifests += csproj[:3]
    if manifests:
        put("dependency_manifest", "pass", 1.0, [f"Found {', '.join(manifests[:6])}"], "")
    else:
        put("dependency_manifest", "fail", 0.0, ["No dependency manifest detected (e.g. package.json, requirements.txt, go.mod, Cargo.toml, pom.xml)"],
            "Declare dependencies in a standard manifest so components can be inventoried (skip if the project truly has no third-party dependencies).")

    # 4 lockfiles
    locks = sorted({lower[p] for p in lower if (_basename(p) in LOCKFILES or _basename(p).startswith("requirements") and _basename(p).endswith(".lock")) and _depth(p) <= 3 and not IGNORED_DIR_RE.search(p)})
    req_pinned = [p for p in paths if _basename(p).startswith("requirements") and _basename(p).endswith(".txt") and not IGNORED_DIR_RE.search(p)]
    if locks:
        put("lockfile", "pass", 1.0, [f"Found {', '.join(locks[:6])}"], "")
    elif req_pinned and not manifests == []:
        put("lockfile", "partial", 0.5, [f"Only {', '.join(req_pinned[:3])} found (pinning not verified)"],
            "Commit a lockfile (e.g. pip-compile/uv.lock/poetry.lock) so exact component versions are reproducible.")
    else:
        put("lockfile", "fail" if manifests else "partial", 0.0 if manifests else 0.5,
            ["No lockfile detected"], "Commit a lockfile for reproducible component versions.")

    # 5 SBOM
    sboms = sorted([p for p in paths if SBOM_NAME_RE.search(p) and not IGNORED_DIR_RE.search(p)])
    asset_sboms = [a.get("name", "") for rel in ev.get("releases", [])[:5] for a in (rel.get("assets") or [])
                   if SBOM_NAME_RE.search("/" + a.get("name", "")) or re.search(r"(sbom|spdx|cyclonedx|\.cdx)", a.get("name", ""), re.I)]
    sboms += [f"release asset: {n}" for n in asset_sboms[:3]]
    sbom_wf = [p for p, t in ev.get("workflow_texts", {}).items()
               if re.search(r"(sbom|syft|cyclonedx|spdx|anchore/sbom-action|dependency-graph/compare)", t, re.I)]
    if sboms:
        put("sbom", "pass", 1.0, [f"SBOM file(s): {', '.join(sboms[:5])}"], "")
    elif sbom_wf:
        put("sbom", "partial", 0.5, [f"SBOM generation referenced in workflow: {', '.join(sbom_wf[:3])}"],
            "Publish the generated CycloneDX/SPDX SBOM with each release and keep it in the technical documentation.")
    else:
        put("sbom", "fail", 0.0, ["No CycloneDX/SPDX SBOM file or SBOM generation step detected"],
            "Generate a machine-readable SBOM (CycloneDX or SPDX) covering at least top-level dependencies and attach it to releases.")

    # 6 automated updates
    upd = [lower[p] for p in lower if p in UPDATE_CONFIGS]
    if upd:
        put("dependency_updates", "pass", 1.0, [f"Found {', '.join(upd)}"], "")
    else:
        put("dependency_updates", "fail", 0.0, ["No .github/dependabot.yml or Renovate config found"],
            "Enable Dependabot or Renovate so vulnerable dependencies are flagged and updated promptly.")

    # 7 CI security
    hits: dict[str, set] = {}
    for p, t in ev.get("workflow_texts", {}).items():
        tl = (t or "").lower()
        for tool in SECURITY_TOOLS:
            if tool in tl or tool in p.lower():
                hits.setdefault(tool, set()).add(p)
    if any(p.lower().startswith(".github/codeql/") for p in paths):
        hits.setdefault("codeql", set()).add(".github/codeql/")
    if hits:
        ev_list = [f"{tool} in {', '.join(sorted(ps))}" for tool, ps in sorted(hits.items())][:6]
        put("ci_security", "pass", 1.0, ev_list, "")
    elif ev.get("workflows"):
        put("ci_security", "partial", 0.25, [f"{len(ev['workflows'])} workflow file(s) but no recognised security scanner"],
            "Add a security scanning step (e.g. CodeQL, Trivy, Semgrep, OSV-Scanner, OSSF Scorecard, dependency review) to CI.")
    else:
        put("ci_security", "fail", 0.0, ["No GitHub Actions workflows found"],
            "Add CI with automated security tests/reviews (SAST and dependency vulnerability scanning).")

    # 8 license
    lic_files = [p for p in paths if _depth(p) == 0 and re.match(r"^(licen[cs]e|copying)(\..*)?$", _basename(p))]
    lic = (meta.get("license") or {}).get("spdx_id")
    if lic_files or (lic and lic not in ("NOASSERTION",)):
        put("license", "pass", 1.0, [f"Licence: {lic or 'file present'}" + (f" ({lic_files[0]})" if lic_files else "")], "")
    elif lic_files == [] and lic == "NOASSERTION":
        put("license", "partial", 0.5, ["Licence file present but SPDX identifier not detected"], "")
    else:
        put("license", "fail", 0.0, ["No licence detected"], "Add a LICENSE file identifying the product's licensing terms.")

    # 9 releases / tags
    releases = [r for r in ev.get("releases", []) if not r.get("draft")]
    tags = ev.get("tags", [])
    rel_ev = []
    if releases:
        latest = releases[0]
        rel_ev.append(f"{len(releases)} recent release(s); latest {latest.get('tag_name')} published {str(latest.get('published_at'))[:10]}")
    if tags:
        rel_ev.append(f"{len(tags)}+ tag(s); newest {tags[0].get('name')}")
    pushed = _parse_dt(meta.get("pushed_at"))
    if releases or tags:
        stale = pushed and (now - pushed).days > 365
        if stale:
            rel_ev.append(f"Repository last pushed {pushed.date()} (>12 months ago)")
            put("release_hygiene", "partial", 0.5, rel_ev, "Confirm the product still receives security updates and publish them as versioned releases.")
        else:
            put("release_hygiene", "pass", 1.0, rel_ev, "")
    else:
        put("release_hygiene", "fail", 0.0, ["No releases or tags found"],
            "Publish versioned releases/tags so security updates can be distributed and referenced.")

    # 10 changelog / release notes
    cl = [p for p in paths if _depth(p) <= 1 and re.match(r"^(change ?log|changes|history|news|releases)(\.(md|rst|txt))?$", _basename(p))]
    if not cl:
        cl = [p for p in paths if p.lower().startswith("docs/") and _depth(p) <= 2
              and re.match(r"^(change ?log|changes|releases)(\.(md|rst|txt))?$", _basename(p))]
    if not cl:
        cl = sorted({p.rsplit("/", 1)[0] + "/" for p in paths if p.lower().startswith(("docs/releases/", "docs/release-notes/", "docs/changelog/"))})
    notes = [r for r in releases if (r.get("body") or "").strip()]
    sec_notes = [r for r in notes if re.search(r"(secur|vulnerab|cve-|ghsa-)", r.get("body") or "", re.I)]
    if cl or len(notes) >= 1:
        e = []
        if cl:
            e.append(f"Found {cl[0]}")
        if notes:
            e.append(f"{len(notes)}/{len(releases)} recent releases have notes")
        if sec_notes:
            e.append(f"{len(sec_notes)} release note(s) mention security fixes")
        if cl or len(notes) >= 2 or sec_notes:
            put("changelog", "pass", 1.0, e, "")
        else:
            put("changelog", "partial", 0.6, e, "Keep a CHANGELOG.md and describe security fixes in release notes / advisories.")
    else:
        put("changelog", "fail", 0.0, ["No CHANGELOG and no release notes found"],
            "Maintain a CHANGELOG.md and publish release notes/advisories describing fixed vulnerabilities and remediation.")

    checks = []
    score = 0.0
    for c in CHECKS:
        r = res[c["id"]]
        pts = round(c["weight"] * r["fraction"], 1)
        score += pts
        checks.append({**{k: c[k] for k in ("id", "title", "weight", "clauses", "why")},
                       "status": r["status"], "points": pts, "evidence": r["evidence"],
                       "recommendation": r["fix"] if r["status"] != "pass" else ""})
    score_i = int(round(score))
    grade = "Strong" if score_i >= 80 else "Moderate" if score_i >= 55 else "Early stage" if score_i >= 30 else "Not ready"
    gaps = [c for c in checks if c["status"] != "pass"]
    gaps.sort(key=lambda c: (c["weight"] - c["points"]), reverse=True)

    # 24h ENISA readiness summary
    if sp and has_contact and enisa:
        enisa_state = "signals_present"
    elif sp or has_contact:
        enisa_state = "partial"
    else:
        enisa_state = "missing"

    return {
        "repository": ev["full_name"],
        "repository_url": meta.get("html_url"),
        "default_branch": ev["branch"],
        "description": meta.get("description"),
        "stars": meta.get("stargazers_count"),
        "archived": meta.get("archived"),
        "score": score_i,
        "max_score": 100,
        "grade": grade,
        "enisa_24h_readiness": enisa_state,
        "checks": checks,
        "gaps": [{"id": g["id"], "title": g["title"], "status": g["status"], "clauses": g["clauses"],
                  "recommendation": g["recommendation"], "points_lost": round(g["weight"] - g["points"], 1)} for g in gaps],
        "summary": {"pass": sum(c["status"] == "pass" for c in checks),
                    "partial": sum(c["status"] == "partial" for c in checks),
                    "fail": sum(c["status"] == "fail" for c in checks)},
        "files_indexed": len(paths),
        "tree_truncated": ev.get("truncated", False),
        "scanned_at": now.isoformat(timespec="seconds"),
        "disclaimer": ("Automated readiness indicator based only on publicly visible repository artifacts. "
                       "It is not a legal compliance assessment, certification or CE-marking determination under Regulation (EU) 2024/2847. "
                       "Many Annex I requirements (e.g. secure-by-default configuration, encryption, technical documentation content) cannot be verified from repository files."),
    }


async def scan(repo_input: str, client: httpx.AsyncClient | None = None, token: str | None = None) -> dict[str, Any]:
    owner, repo = parse_repo(repo_input)
    own = client is None
    client = client or httpx.AsyncClient(follow_redirects=True)
    try:
        gh = GitHub(client, token)
        ev = await gather(gh, owner, repo)
        report = evaluate(ev)
        report["github_api"] = {"calls": ev["api_calls"], "rate_remaining": ev["rate_remaining"],
                                "authenticated": ev["authenticated"]}
        return report
    finally:
        if own:
            await client.aclose()
