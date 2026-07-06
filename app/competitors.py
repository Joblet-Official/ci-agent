"""Competitor watchlist — 22 named competitors across 3 tiers + wildcard keywords.

The Slack approval flow appends new competitors to ``TIERS`` by rewriting this
file in place via :func:`save_competitors`. Manual edits to existing companies
stay safe — the rewriter only re-emits the known structure.

Per-company fields:
    name              str               Display name.
    aliases           list[str]         Extra names searched alongside the primary.
    search_context    str               Appended to the bare "{company}" template
                                        to disambiguate generic names.
    domain            str               Marketing site (informational).
    blog_rss          str               RSS feed (or "" if none).
    notes             str               Strategic context for humans.
    custom_queries    list[str] | None  If set, replaces all template expansion.
                                        Used for highly ambiguous names like
                                        Indeed / LinkedIn where templated boolean
                                        queries pick up too much off-topic noise.
    strict_filter     bool              True = require the competitor name AND a
                                        recruitment-industry keyword in the
                                        title/snippet (kills false positives).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any


# ── Tier-keyed dict of competitor dicts ──────────────────────────────────────

TIERS: dict[str, dict[str, Any]] = {
    "tier_1_direct": {
        "description": (
            "Pure-play programmatic job advertising platforms and recruitment "
            "marketing platforms that compete head-to-head with Joveo."
        ),
        "priority": "critical",
        "companies": [
            {
                "name": "Appcast",
                "aliases": [
                    "Clickcast",
                    "AppcastOne",
                    "Appcast Xcelerate",
                    "AppcastEngage",
                ],
                "search_context": "recruiting",
                "domain": "appcast.io",
                "blog_rss": "https://www.appcast.io/blog/feed/",
                "notes": (
                    "Market leader. Pay-per-applicant. Owned by StepStone Group. "
                    "Acquired Bayard Advertising 2023."
                ),
            },
            {
                "name": "PandoLogic",
                "aliases": [
                    "Veritone Hire",
                    "pandoIQ",
                    "Veritone Hire Programmatic",
                    "Broadbean",
                ],
                "search_context": "recruiting",
                "domain": "pandologic.com",
                "blog_rss": "",
                "notes": (
                    "Owned by Veritone. Combined with Broadbean (7000+ boards). "
                    "Autonomous programmatic engine."
                ),
            },
            {
                "name": "Recruitics",
                "aliases": [],
                "search_context": "recruitment marketing",
                "domain": "recruitics.com",
                "blog_rss": "",
                "notes": "Hybrid platform + managed service agency. Strong with Fortune 1000.",
            },
            {
                "name": "Radancy",
                "aliases": [
                    "TMP Worldwide",
                ],
                "search_context": "talent acquisition",
                "domain": "radancy.com",
                "blog_rss": "https://blog.radancy.com/feed/",
                "notes": "Full Talent Acquisition Cloud. Enterprise. Pushing 'Agentic AI' in 2026.",
            },
            {
                "name": "Talroo",
                "aliases": [
                    "Talroo Pro",
                    "Talroo Insights",
                ],
                "search_context": "job advertising",
                "domain": "talroo.com",
                "blog_rss": "",
                "notes": "Focused on frontline/essential/hourly workers. Talent-matching marketplace.",
            },
            {
                "name": "VONQ",
                "aliases": [],
                "search_context": "recruitment marketing job posting",
                "domain": "vonq.com",
                "blog_rss": "",
                "notes": (
                    "Europe-headquartered. 5000+ posting channels. Partnered with Employ for "
                    "CPA hiring. New CEO ex-IBM/LinkedIn."
                ),
            },
            {
                "name": "Aimwel",
                "aliases": [],
                "search_context": "programmatic job advertising",
                "strict_filter": True,
                "domain": "aimwel.com",
                "blog_rss": "",
                "notes": (
                    "~500K campaigns/day. Micro-level optimization. "
                    "Strong in Europe and staffing agencies."
                ),
            },
            {
                "name": "Symphony Talent",
                "aliases": [
                    "SmashFlyX",
                ],
                "search_context": "recruitment marketing CRM",
                "strict_filter": True,
                "domain": "symphonytalent.com",
                "blog_rss": "",
                "notes": (
                    "CRM + programmatic + career sites + conversational AI. "
                    "Closest product match to Joveo's full suite. Enterprise."
                ),
            },
        ],
    },
    "tier_2_close": {
        "description": "Compete in specific segments, geographies, or capabilities.",
        "priority": "high",
        "companies": [
            {
                "name": "Wonderkind",
                "aliases": [],
                "search_context": "recruitment advertising social media",
                "domain": "wonderkind.com",
                "notes": "Social-media-first programmatic. Visual social campaigns on Meta/Google/LinkedIn.",
            },
            {
                "name": "Adway",
                "aliases": [],
                "search_context": "social recruiting automation HR",
                "strict_filter": True,
                "domain": "adway.ai",
                "notes": "Social recruiting automation. Employer branding + job distribution.",
            },
            {
                "name": "Talentify",
                "aliases": [],
                "search_context": "programmatic job advertising",
                "domain": "talentify.io",
                "notes": "Programmatic with Indeed optimization. Mobile-first. High-volume.",
            },
            {
                "name": "JobTarget",
                "aliases": [],
                "search_context": "job board distribution recruiting",
                "domain": "jobtarget.com",
                "notes": "25,000+ job boards. Rules-based programmatic. OFCCP compliance.",
            },
            {
                "name": "SmartDreamers",
                "aliases": [],
                "search_context": "recruitment marketing automation",
                "domain": "smartdreamers.com",
                "notes": (
                    "Recruitment marketing automation. Multi-channel ads (Facebook, "
                    "Google, LinkedIn, TikTok, Reddit). Growing overlap with Joveo."
                ),
            },
        ],
    },
    "tier_3_adjacent": {
        "description": "Expanding into Joveo's space or could cannibalize the value prop.",
        "priority": "medium",
        "companies": [
            {
                "name": "Phenom",
                "aliases": [
                    "PhenomPeople",
                    "Phenom Applied AI",
                ],
                "search_context": "talent acquisition HR",
                "strict_filter": True,
                "domain": "phenom.com",
                "notes": "Talent experience management. AI career sites, chatbots. Expanding into programmatic.",
            },
            {
                "name": "SmartRecruiters",
                "aliases": [
                    "SmartDistribute",
                    "SmartCRM",
                ],
                "search_context": "ATS recruiting",
                "domain": "smartrecruiters.com",
                "notes": (
                    "Full ATS. SmartDistribute auto-posts to 2700+ boards. "
                    "Could reduce need for standalone programmatic."
                ),
            },
            {
                "name": "iCIMS",
                "aliases": [],
                "search_context": "talent cloud ATS recruiting",
                "domain": "icims.com",
                "notes": "Major ATS/talent cloud. Joveo is a marketplace partner but so is Appcast.",
            },
            {
                "name": "Indeed",
                "aliases": [],
                "search_context": "job search hiring platform",
                "strict_filter": True,
                "custom_queries": [
                    "Indeed sponsored jobs update",
                    "Indeed job advertising changes",
                    "Indeed employer pricing",
                    "Indeed hiring platform new features",
                    "Indeed recruitment product launch",
                    "Indeed apply changes employers",
                ],
                "domain": "indeed.com",
                "notes": "Not a direct competitor but competes for the same ad budget.",
            },
            {
                "name": "LinkedIn",
                "aliases": [
                    "LinkedIn Recruiter",
                ],
                "search_context": "hiring recruiting talent",
                "strict_filter": True,
                "custom_queries": [
                    "LinkedIn Recruiter new features",
                    "LinkedIn job posting pricing",
                    "LinkedIn hiring product update",
                    "LinkedIn sponsored jobs changes",
                    "LinkedIn talent solutions update",
                    "LinkedIn recruitment advertising",
                ],
                "domain": "linkedin.com",
                "notes": "Competes for recruitment ad budget allocation.",
            },
            {
                "name": "Jobvite",
                "aliases": [],
                "search_context": "talent acquisition recruiting",
                "domain": "jobvite.com",
                "notes": "TA platform with recruitment marketing. Building out ad distribution.",
            },
            {
                "name": "Beamery",
                "aliases": [],
                "search_context": "talent CRM recruiting",
                "strict_filter": True,
                "domain": "beamery.com",
                "notes": "Talent CRM. Natural expansion path toward programmatic.",
            },
            {
                "name": "JobAdX",
                "aliases": [
                    "Shaker Recruitment Marketing",
                ],
                "search_context": "programmatic job advertising",
                "domain": "jobadx.com",
                "notes": (
                    "Now part of Shaker Recruitment Marketing (2025). "
                    "RTB platform. Uncertain future direction."
                ),
            },
            {
                "name": "Perengo",
                "aliases": [],
                "search_context": "recruitment programmatic DSP",
                "domain": "perengo.com",
                "notes": "Recruitment-specific DSP. Limited market presence and public information.",
            },
        ],
    },
}


# ── Wildcard search keywords for the discovery pipeline ─────────────────────

WILDCARD_KEYWORDS: list[str] = [
    "programmatic job advertising acquisition",
    "recruitment marketing funding",
    "recruitment adtech startup",
    "programmatic hiring new entrant",
]


# ── Industry RSS feeds ──────────────────────────────────────────────────────

# Articles from these feeds get matched against the watchlist (keyword scan
# of title + snippet). Unmatched articles flow into the discovery pipeline.
INDUSTRY_RSS_FEEDS: list[dict[str, str]] = [
    {"name": "HR Dive",          "url": "https://www.hrdive.com/feeds/news/"},
    {"name": "Recruiting Daily", "url": "https://recruitingdaily.com/feed/"},
]


# ── Search query templates ──────────────────────────────────────────────────

# {company} is replaced per competitor (primary name + each alias).
SEARCH_QUERY_TEMPLATES: list[str] = [
    "{company}",
    "{company} announcement",
    "{company} partnership",
    "{company} funding",
    "{company} product launch",
    "{company} acquisition",
]


# ── Convenience accessors ───────────────────────────────────────────────────

NAMED_TIERS: tuple[str, ...] = ("tier_1_direct", "tier_2_close", "tier_3_adjacent")

TIER_DISPLAY: dict[str, str] = {
    "tier_1_direct": "Tier 1 — Direct Competitors",
    "tier_2_close": "Tier 2 — Close Competitors",
    "tier_3_adjacent": "Tier 3 — Adjacent / Expanding",
}


def all_companies() -> list[dict[str, Any]]:
    """Flat list of every competitor across the named tiers, with `_tier_key`
    stamped on each entry so callers don't have to maintain the back-pointer."""
    out: list[dict[str, Any]] = []
    for tier_key in NAMED_TIERS:
        for company in TIERS.get(tier_key, {}).get("companies", []):
            out.append({**company, "_tier_key": tier_key})
    return out


def companies_by_tier() -> dict[str, list[str]]:
    """tier_key → list of display names."""
    return {
        tier_key: [c["name"] for c in TIERS.get(tier_key, {}).get("companies", [])]
        for tier_key in NAMED_TIERS
    }


def known_names_lower() -> set[str]:
    """Lowercased set of every name + alias. Used by the discovery filter
    so the LLM can't propose a competitor we already track."""
    out: set[str] = {"joveo"}
    for c in all_companies():
        out.add(c["name"].lower())
        for alias in c.get("aliases", []):
            out.add(alias.lower())
    return out


def default_search_context_for_tier(tier_key: str) -> str:
    """Suggested search context when an approved competitor doesn't have one yet."""
    return {
        "tier_1_direct": "programmatic job advertising",
        "tier_2_close": "recruitment marketing",
        "tier_3_adjacent": "talent acquisition",
    }.get(tier_key, "recruiting")


def merge_approved_into_tiers(approved: list[dict[str, Any]]) -> int:
    """Merge sheet-approved competitors into the in-memory ``TIERS`` dict.

    Used by the cron handler on Vercel where ``save_competitors()`` can't write
    to the read-only filesystem — the sheet is the source of truth for any
    competitor approved via Slack. Idempotent on ``name`` (case-insensitive)
    so re-runs and overlap with file-defined competitors are safe.

    Each entry must include ``_tier_key`` plus the usual TIERS fields
    (name, aliases, search_context, domain, blog_rss, notes).

    Returns the number of NEW competitors actually added.
    """
    added = 0
    for entry in approved:
        tier_key = entry.get("_tier_key")
        name = (entry.get("name") or "").strip()
        if not name or tier_key not in NAMED_TIERS:
            continue
        bucket = TIERS.setdefault(tier_key, {"companies": []}).setdefault("companies", [])
        existing_lower = {(c.get("name") or "").lower() for c in bucket}
        if name.lower() in existing_lower:
            continue
        # Strip the routing key before storing — TIERS entries shouldn't carry it.
        clean = {k: v for k, v in entry.items() if k != "_tier_key"}
        clean.setdefault("aliases", [])
        clean.setdefault("blog_rss", "")
        clean.setdefault("search_context", default_search_context_for_tier(tier_key))
        bucket.append(clean)
        added += 1
    return added


# ── Persistence: rewrite this very file when a competitor is approved ───────

def save_competitors(
    *,
    tiers: dict[str, dict[str, Any]] | None = None,
    wildcard_keywords: list[str] | None = None,
    target_path: str | None = None,
) -> None:
    """Rewrite ``app/competitors.py`` with updated TIERS / WILDCARD_KEYWORDS.

    Called from the Slack approval handler. The rewriter preserves the
    docstring, imports, and accessor functions verbatim — it only swaps out
    the TIERS, WILDCARD_KEYWORDS, and INDUSTRY_RSS_FEEDS literals.
    """
    tiers = tiers if tiers is not None else TIERS
    wildcard_keywords = (
        wildcard_keywords if wildcard_keywords is not None else WILDCARD_KEYWORDS
    )

    target = Path(target_path) if target_path else Path(__file__).resolve()
    if not target.exists():
        raise FileNotFoundError(f"competitors.py not found at {target}")

    new_text = _build_module_source(tiers, wildcard_keywords)
    target.write_text(new_text, encoding="utf-8")


# ── Module-source serialiser (private) ──────────────────────────────────────

def _build_module_source(
    tiers: dict[str, dict[str, Any]],
    wildcard_keywords: list[str],
) -> str:
    """Render the current module's source with the supplied tiers + keywords.

    Keeps the docstring + imports at the top and the accessor functions at
    the bottom intact. Only the data literals are regenerated.
    """
    here = Path(__file__).resolve()
    original = here.read_text(encoding="utf-8")

    pre, _, _ = original.partition("# ── Tier-keyed dict of competitor dicts")
    _, _, post = original.partition(
        "# ── Industry RSS feeds ──────────────────────────────────────────────────────"
    )

    buf = io.StringIO()
    buf.write(pre.rstrip())
    buf.write("\n\n")
    buf.write(
        "# ── Tier-keyed dict of competitor dicts ─────────────────────────────────────\n\n"
    )
    buf.write("TIERS: dict[str, dict[str, Any]] = ")
    buf.write(_format_tiers(tiers))
    buf.write("\n\n\n")
    buf.write(
        "# ── Wildcard search keywords for the discovery pipeline ─────────────────────\n\n"
    )
    buf.write("WILDCARD_KEYWORDS: list[str] = ")
    buf.write(_format_string_list(wildcard_keywords, base_indent=0))
    buf.write("\n\n\n")
    buf.write(
        "# ── Industry RSS feeds ──────────────────────────────────────────────────────\n"
    )
    buf.write(post)
    return buf.getvalue()


def _format_tiers(tiers: dict[str, dict[str, Any]]) -> str:
    """Pretty-print TIERS with stable, copy-pasteable indentation.

    Indent map (4-space increments):
       0:  TIERS = {
       4:      "tier_key": {
       8:          "description": "...",
      12:          { (start of company dict)
      16:              "name": "...",
      20:                  "AliasName",   (alias list item)
    """
    out: list[str] = ["{"]
    for tier_key, tier_data in tiers.items():
        out.append(f"    {_q(tier_key)}: {{")
        if "description" in tier_data:
            out.append(f"        \"description\": {_q(tier_data['description'])},")
        if "priority" in tier_data:
            out.append(f"        \"priority\": {_q(tier_data['priority'])},")
        out.append("        \"companies\": [")
        for company in tier_data.get("companies", []):
            out.append("            {")
            for key, val in company.items():
                if key == "_tier_key":
                    continue  # synthetic field stamped by all_companies()
                out.append(_format_field(key, val, key_indent=16))
            out.append("            },")
        out.append("        ],")
        out.append("    },")
    out.append("}")
    return "\n".join(out)


def _format_field(key: str, val: Any, *, key_indent: int) -> str:
    pad = " " * key_indent
    return f"{pad}{_q(key)}: {_format_value(val, key_indent=key_indent)},"


def _format_value(val: Any, *, key_indent: int) -> str:
    if isinstance(val, bool):  # bool is a subclass of int — check first
        return "True" if val else "False"
    if isinstance(val, str):
        return _q(val)
    if isinstance(val, list):
        if not val:
            return "[]"
        if all(isinstance(item, str) for item in val):
            return _format_string_list(val, base_indent=key_indent)
    return repr(val)


def _format_string_list(items: list[str], *, base_indent: int) -> str:
    """Multi-line string-list literal.

    Items at ``base_indent + 4``, closing ``]`` at ``base_indent`` so the
    block lines up cleanly after the key it's being assigned to.
    """
    if not items:
        return "[]"
    item_pad = " " * (base_indent + 4)
    close_pad = " " * base_indent
    inner = ",\n".join(f"{item_pad}{_q(item)}" for item in items)
    return f"[\n{inner},\n{close_pad}]"


def _q(s: str) -> str:
    """Always emit double-quoted strings; escape backslashes + double-quotes."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
