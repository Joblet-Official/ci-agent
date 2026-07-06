"""Pipeline IO + business logic — single-file by design (mirrors Publisher-Intel).

Public entry points (called from ``app.scheduler`` and ``api/index.py``):

  News collection
    ``collect_competitor_news()``     all 22 competitors → matched + unmatched buckets

  Cleanup
    ``deduplicate_news()``             URL-exact + title-similarity dedup
    ``filter_ledger()``                drop URLs/titles already in CIv2-SentEvents

  LLM stages
    ``discover_new_competitors()``     unmatched articles → DiscoveredCompetitor objects
    ``rank_events()``                  anchored 1-10 scoring (writes ``relevance_score``)
    ``enrich_events()``                Joveo-first take + impact category

  Persistence (Google Sheets)
    ``load_sent_events_urls()``        URL+title sets for the ledger filter
    ``save_sent_events()``             append fresh events after Slack delivery
    ``load_pending_competitors()``     read all rows from CIv2-PendingCompetitors
    ``append_pending_competitors()``   add newly discovered (status=pending)
    ``update_pending_status()``        set status=approved|rejected for one row

  Slack
    ``post_to_slack_webhook()``        weekly brief via the existing webhook
    ``post_to_slack_with_blocks()``    approval message via bot token + chat.postMessage
"""

from __future__ import annotations

import datetime
import difflib
import html
import json
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable

import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from google.oauth2.service_account import Credentials
import gspread
from gspread.exceptions import WorksheetNotFound

from . import competitors as competitors_cfg
from .config import Settings

logger = logging.getLogger(__name__)


REPO_ROOT = Path(__file__).resolve().parents[1]
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"
USER_AGENT = "Mozilla/5.0 (compatible; JoveoCIBot/2.0)"
REQUEST_TIMEOUT = 20


# ── Data models ─────────────────────────────────────────────────────────────

@dataclass
class RawArticle:
    """A single news article, pre-deduplication."""
    title: str
    url: str
    source: str
    snippet: str
    published_date: str          # ISO format or empty string
    matched_competitor: str       # competitor name or "unknown"
    competitor_tier: str          # tier_1_direct / tier_2_close / tier_3_adjacent / unmatched


@dataclass
class Event:
    """A scored + enriched competitor news event ready for the brief."""
    competitor_name: str
    competitor_tier: str
    title: str
    url: str
    source: str
    summary: str
    relevance_score: float | None = None
    joveo_take: str | None = None
    impact: str = "NEUTRAL"        # THREAT / OPPORTUNITY / NEUTRAL


@dataclass
class DiscoveredCompetitor:
    """A new competitor candidate from the discovery LLM call."""
    name: str
    what_they_do: str
    suggested_tier: str           # tier_1_direct / tier_2_close / tier_3_adjacent
    source_article_url: str
    source_article_title: str
    discovered_date: str          # YYYY-MM-DD UTC


# ── Small helpers ───────────────────────────────────────────────────────────

def _strip_html(text: str) -> str:
    """Strip HTML tags + decode entities. Idempotent."""
    if not text:
        return ""
    cleaned = BeautifulSoup(text, "html.parser").get_text(separator=" ")
    return html.unescape(re.sub(r"\s+", " ", cleaned).strip())


def normalize_title(title: str) -> str:
    """Lowercase + collapse non-alphanumerics so headline variations from
    different outlets collapse to the same comparable string."""
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


# Cheap multilingual industry-keyword guard for the strict-filter check.
INDUSTRY_KEYWORDS = re.compile(
    r"\b(?:recruit(?:ing|ment|er)?|hir(?:ing|e)|talent\s*acquisition|"
    r"job\s*advertis(?:ing|ement)|HR\s*tech|programmatic|ATS|"
    r"staffing|employer\s*branding|candidate|job\s*board|"
    r"job\s*post(?:ing)?|sponsored\s*jobs?)\b",
    re.IGNORECASE,
)


def _article_mentions_competitor(
    article: RawArticle,
    name: str,
    aliases: list[str],
    *,
    strict: bool,
) -> bool:
    """Post-collection relevance gate. Strict mode requires name AND an
    industry keyword (kills off-topic matches for ambiguous names like
    Indeed/LinkedIn/Phenom)."""
    text = f"{article.title} {article.snippet}"
    text_lower = text.lower()
    candidates = [name.lower()] + [a.lower() for a in aliases]
    if not any(c in text_lower for c in candidates):
        return False
    if strict and not INDUSTRY_KEYWORDS.search(text):
        return False
    return True


def _to_iso(pub_date: str) -> str:
    """Best-effort RFC-822 → ISO-8601. Returns input unchanged if parse fails."""
    if not pub_date:
        return ""
    try:
        dt = parsedate_to_datetime(pub_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.isoformat()
    except (TypeError, ValueError):
        return pub_date


# ── Gemini client (with retry on 429 + 503) ─────────────────────────────────

def _gemini_call(
    *,
    settings: Settings,
    user_prompt: str,
    system_prompt: str | None = None,
    max_tokens: int = 4000,
    retries: int = 3,
) -> str:
    """Single Gemini call with retry on rate-limit + transient overload errors.

    Both 429 (RESOURCE_EXHAUSTED) and 503 (UNAVAILABLE) are transient on the
    free tier — we back off exponentially and retry. Caller is expected to
    wrap us in a ``try/except`` for the cases where every retry fails.
    """
    if not settings.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is not set.")

    client = genai.Client(api_key=settings.gemini_api_key)
    config = types.GenerateContentConfig(max_output_tokens=max_tokens)
    if system_prompt:
        config.system_instruction = system_prompt

    for attempt in range(retries + 1):
        try:
            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=user_prompt,
                config=config,
            )
            return (response.text or "").strip()
        except Exception as exc:
            msg = str(exc)
            transient = "429" in msg or "503" in msg or "rate" in msg.lower() or "UNAVAILABLE" in msg
            if transient and attempt < retries:
                delay = 30 * (attempt + 1)
                logger.warning(
                    "Gemini transient error (attempt %d/%d). Sleeping %ds: %s",
                    attempt + 1, retries, delay, msg[:120],
                )
                time.sleep(delay)
                continue
            logger.error("Gemini call failed: %s", exc)
            raise
    return ""


def _extract_json(text: str) -> Any:
    """Strip markdown code fences and parse the first JSON object/array."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    for start_char, end_char in (("[", "]"), ("{", "}")):
        idx = text.find(start_char)
        if idx == -1:
            continue
        depth = 0
        for i, ch in enumerate(text[idx:], start=idx):
            if ch == start_char:
                depth += 1
            elif ch == end_char:
                depth -= 1
                if depth == 0:
                    return json.loads(text[idx : i + 1])
    raise ValueError(f"No JSON found in LLM response: {text[:200]}")


# ── News collection ─────────────────────────────────────────────────────────

def _fetch_google_news_rss(
    query: str,
    *,
    max_results: int,
    lookback_days: int,
) -> list[dict]:
    """One Google News RSS query → list of article dicts."""
    if max_results <= 0:
        return []
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        days=lookback_days,
    )
    params = {
        "q": query,
        "hl": "en-US",
        "gl": "US",
        "ceid": "US:en",
    }
    url = f"{GOOGLE_NEWS_RSS_URL}?{urllib.parse.urlencode(params)}"
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            logger.warning("Google News RSS HTTP %d for '%s'", resp.status_code, query)
            return []
        root = ET.fromstring(resp.text)
        channel = root.find("channel")
        if channel is None:
            return []
        items: list[dict] = []
        for item in channel.findall("item"):
            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            pub_date_el = item.find("pubDate")
            if title_el is None or link_el is None:
                continue
            published_iso = ""
            if pub_date_el is not None and pub_date_el.text:
                published_iso = _to_iso(pub_date_el.text)
                # Skip stories older than the lookback window.
                try:
                    parsed = datetime.datetime.fromisoformat(published_iso)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                    if parsed < cutoff:
                        continue
                except (TypeError, ValueError):
                    pass
            items.append({
                "title": _strip_html(title_el.text or ""),
                "url": (link_el.text or "").strip(),
                "snippet": _strip_html((desc_el.text or "") if desc_el is not None else "")[:300],
                "published_date": published_iso,
                "source": "Google News RSS",
            })
            if len(items) >= max_results:
                break
        logger.info("Google News RSS: %d items for '%s'", len(items), query)
        return items
    except Exception:
        logger.exception("Google News RSS failed for '%s'", query)
        return []


def _fetch_gnews_api(query: str, *, settings: Settings, max_articles: int = 10) -> list[dict]:
    """Optional secondary source. Fails soft if the key is missing."""
    if not settings.gnews_api_key:
        return []
    cutoff = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(days=settings.news_lookback_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "q": query,
        "lang": "en",
        "max": max_articles,
        "apikey": settings.gnews_api_key,
        "from": cutoff,
    }
    try:
        resp = requests.get(
            "https://gnews.io/api/v4/search",
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        articles = resp.json().get("articles", [])
    except requests.HTTPError as exc:
        logger.warning("GNews HTTP error for '%s': %s", query, exc)
        return []
    except Exception:
        logger.exception("GNews failed for '%s'", query)
        return []
    return [
        {
            "title": _strip_html(a.get("title", "")),
            "url": a.get("url", ""),
            "snippet": _strip_html(a.get("description", "") or a.get("content", ""))[:300],
            "published_date": a.get("publishedAt", ""),
            "source": f"GNews ({(a.get('source') or {}).get('name', '')})".strip(" ()"),
        }
        for a in articles
    ]


def _fetch_industry_rss(feed_url: str, *, source_label: str) -> list[dict]:
    """Generic RSS feed fetcher for industry sources (HR Dive, Recruiting Daily)."""
    try:
        resp = requests.get(feed_url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            logger.warning("Industry feed %s returned HTTP %d", feed_url, resp.status_code)
            return []
        root = ET.fromstring(resp.text)
        channel = root.find("channel")
        if channel is None:
            return []
        out: list[dict] = []
        for item in channel.findall("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if not title or not link:
                continue
            out.append({
                "title": _strip_html(title),
                "url": link,
                "snippet": _strip_html(desc)[:300],
                "published_date": _to_iso(pub),
                "source": source_label,
            })
        return out
    except Exception:
        logger.exception("Failed to fetch industry feed %s", feed_url)
        return []


def _build_search_terms(name: str, aliases: list[str], context: str, template: str) -> list[str]:
    """Expand a query template across the primary name + each alias."""
    terms: list[str] = []
    for n in [name] + aliases:
        base = template.replace("{company}", n)
        # Append search_context only on the bare "{company}" template to
        # disambiguate single-word names.
        if context and template == "{company}":
            base = f"{base} {context}"
        terms.append(base)
    return terms


def _dict_to_article(item: dict, competitor: str, tier: str) -> RawArticle:
    return RawArticle(
        title=item.get("title", ""),
        url=item.get("url", ""),
        source=item.get("source", "Google News RSS"),
        snippet=item.get("snippet", "")[:300],
        published_date=item.get("published_date", "") or "",
        matched_competitor=competitor,
        competitor_tier=tier,
    )


def collect_competitor_news(
    settings: Settings,
) -> tuple[dict[str, list[RawArticle]], list[RawArticle]]:
    """Run the full collection: per-competitor queries + wildcard + industry RSS.

    Returns
    -------
    (competitor_articles, unmatched)
        ``competitor_articles`` has every tracked competitor as a key (empty
        list means no news this run). ``unmatched`` flows into the discovery
        pipeline.
    """
    competitor_articles: dict[str, list[RawArticle]] = {
        c["name"]: [] for c in competitors_cfg.all_companies()
    }
    unmatched: list[RawArticle] = []
    seen_urls: set[str] = set()

    def add_for(article: RawArticle, competitor: str) -> None:
        if not article.url or article.url in seen_urls:
            return
        seen_urls.add(article.url)
        if competitor in competitor_articles:
            competitor_articles[competitor].append(article)
        else:
            unmatched.append(article)

    def add_unmatched(article: RawArticle) -> None:
        if not article.url or article.url in seen_urls:
            return
        seen_urls.add(article.url)
        unmatched.append(article)

    templates = competitors_cfg.SEARCH_QUERY_TEMPLATES

    # 1. Per-competitor searches.
    for c in competitors_cfg.all_companies():
        name = c["name"]
        tier = c["_tier_key"]
        aliases = c.get("aliases", [])
        context = c.get("search_context", "")
        custom = c.get("custom_queries")
        logger.info("Collecting for: %s (%s)", name, tier)

        # Custom queries override all template expansion.
        if custom:
            for query in custom:
                for item in _fetch_google_news_rss(
                    query,
                    max_results=settings.google_news_max_results,
                    lookback_days=settings.news_lookback_days,
                ):
                    add_for(_dict_to_article(item, name, tier), name)
            # GNews API on the first custom query (saves API quota).
            for item in _fetch_gnews_api(custom[0], settings=settings):
                add_for(_dict_to_article(item, name, tier), name)
            continue

        # Standard template fan-out.
        for template in templates:
            for query in _build_search_terms(name, aliases, context, template):
                for item in _fetch_google_news_rss(
                    query,
                    max_results=settings.google_news_max_results,
                    lookback_days=settings.news_lookback_days,
                ):
                    add_for(_dict_to_article(item, name, tier), name)
            # GNews only on the bare "{company}" template — saves the rate-limited budget.
            if template == "{company}":
                primary = f"{name} {context}".strip() if context else name
                for item in _fetch_gnews_api(primary, settings=settings):
                    add_for(_dict_to_article(item, name, tier), name)

    # 2. Wildcard keyword queries → unmatched bucket.
    for keyword in competitors_cfg.WILDCARD_KEYWORDS:
        logger.info("Wildcard query: %s", keyword)
        for item in _fetch_google_news_rss(
            keyword,
            max_results=settings.google_news_max_results,
            lookback_days=settings.news_lookback_days,
        ):
            add_unmatched(_dict_to_article(item, "unknown", "unmatched"))

    # 3. Industry RSS feeds — auto-attach to known competitors by name match.
    known_keywords = []
    for c in competitors_cfg.all_companies():
        known_keywords.append(c["name"])
        known_keywords.extend(c.get("aliases", []))

    for feed in competitors_cfg.INDUSTRY_RSS_FEEDS:
        if not feed.get("url"):
            continue
        logger.info("Fetching industry feed: %s", feed["name"])
        raw = _fetch_industry_rss(feed["url"], source_label=f"{feed['name']} RSS")
        for item in raw:
            article = _dict_to_article(item, "unknown", "unmatched")
            attached = False
            text = f"{article.title} {article.snippet}".lower()
            for kw in known_keywords:
                if kw.lower() in text:
                    canonical = _resolve_canonical_name(kw)
                    if canonical and canonical in competitor_articles:
                        article.matched_competitor = canonical
                        article.competitor_tier = _tier_for_competitor(canonical)
                        add_for(article, canonical)
                        attached = True
                        break
            if not attached:
                add_unmatched(article)

    # 4. Post-collection relevance filter — drop incidental name matches.
    competitor_articles, dropped = _apply_relevance_filter(competitor_articles)
    if dropped:
        logger.info("Relevance filter dropped %d false positives", dropped)

    matched_total = sum(len(v) for v in competitor_articles.values())
    logger.info(
        "Collection complete: %d matched, %d unmatched",
        matched_total, len(unmatched),
    )
    return competitor_articles, unmatched


def _resolve_canonical_name(alias_or_name: str) -> str | None:
    for c in competitors_cfg.all_companies():
        if alias_or_name == c["name"] or alias_or_name in c.get("aliases", []):
            return c["name"]
    return None


def _tier_for_competitor(name: str) -> str:
    for c in competitors_cfg.all_companies():
        if c["name"] == name:
            return c["_tier_key"]
    return "unknown"


def _apply_relevance_filter(
    competitor_articles: dict[str, list[RawArticle]],
) -> tuple[dict[str, list[RawArticle]], int]:
    result: dict[str, list[RawArticle]] = {}
    dropped = 0
    for c in competitors_cfg.all_companies():
        name = c["name"]
        articles = competitor_articles.get(name, [])
        kept: list[RawArticle] = []
        for a in articles:
            # Blog feeds for the company itself are always kept (own content).
            if a.source.endswith(" blog"):
                kept.append(a)
                continue
            if _article_mentions_competitor(
                a, name, c.get("aliases", []),
                strict=c.get("strict_filter", False),
            ):
                kept.append(a)
            else:
                dropped += 1
        result[name] = kept
    return result, dropped


# ── Dedup + ledger filter ───────────────────────────────────────────────────

def deduplicate_news(
    articles: list[RawArticle],
    *,
    threshold: float,
) -> list[RawArticle]:
    """Two-pass dedup: URL exact, then title similarity using ``difflib``."""
    # Pass 1: URL exact dedup.
    seen_urls: set[str] = set()
    url_unique: list[RawArticle] = []
    for a in articles:
        if not a.url or a.url in seen_urls:
            continue
        seen_urls.add(a.url)
        url_unique.append(a)

    # Pass 2: drop near-duplicate titles. Without this, a single viral story
    # can burn 3+ slots in the brief.
    deduped: list[RawArticle] = []
    kept_titles: list[str] = []
    for a in url_unique:
        title_norm = normalize_title(a.title)
        if not title_norm:
            deduped.append(a)
            continue
        is_dup = any(
            difflib.SequenceMatcher(None, title_norm, kept).ratio() >= threshold
            for kept in kept_titles
        )
        if is_dup:
            continue
        kept_titles.append(title_norm)
        deduped.append(a)
    return deduped


def filter_ledger(
    articles: list[RawArticle],
    sent_urls: set[str],
    sent_titles: list[str],
    *,
    threshold: float,
) -> list[RawArticle]:
    """Drop articles whose URL is in the ledger or whose title is a near-duplicate
    of a previously-sent title.

    The title check protects against Google News RSS redirect URLs that change
    between runs even for the same article.
    """
    sent_norm = [normalize_title(t) for t in sent_titles]
    fresh: list[RawArticle] = []
    for a in articles:
        if a.url in sent_urls:
            continue
        title_norm = normalize_title(a.title)
        if title_norm and any(
            difflib.SequenceMatcher(None, title_norm, t).ratio() >= threshold
            for t in sent_norm
        ):
            continue
        fresh.append(a)
    return fresh


# ── Discovery (LLM) ─────────────────────────────────────────────────────────

DISCOVERY_BATCH_SIZE = 10


def discover_new_competitors(
    unmatched: list[RawArticle],
    *,
    settings: Settings,
    already_pending_or_rejected: set[str],
) -> list[DiscoveredCompetitor]:
    """Ask Gemini to extract recruitment-tech companies from unmatched articles.

    Caller is responsible for passing ``already_pending_or_rejected`` so the
    LLM doesn't keep proposing names we've already actioned on.
    """
    if not unmatched:
        logger.info("No unmatched articles — skipping discovery.")
        return []

    skip_names = competitors_cfg.known_names_lower() | {
        n.lower() for n in already_pending_or_rejected
    }
    known_csv = ", ".join(sorted(competitors_cfg.known_names_lower()))

    all_discovered: list[dict] = []

    for start in range(0, len(unmatched), DISCOVERY_BATCH_SIZE):
        batch = unmatched[start : start + DISCOVERY_BATCH_SIZE]
        articles_text = "\n\n".join(
            f"[{j}] Title: {a.title}\nSnippet: {a.snippet}\nURL: {a.url}"
            for j, a in enumerate(batch)
        )
        prompt = (
            "You are analysing news articles from the recruitment marketing and "
            "job advertising industry.\n\n"
            "For each article below, extract any company names mentioned that "
            "appear to be in the recruitment marketing, programmatic job "
            "advertising, or talent acquisition technology space.\n\n"
            f"Do NOT include: Joveo, or any of these already-tracked companies: {known_csv}\n\n"
            f"Articles:\n{articles_text}\n\n"
            "Respond with ONLY a JSON array of objects:\n"
            "[\n"
            "  {\n"
            '    "company_name": "...",\n'
            '    "what_they_do": "One sentence description from the article context",\n'
            '    "article_title": "Title of the article where they were found",\n'
            '    "article_url": "URL of the article",\n'
            '    "suggested_tier": "tier_2_close or tier_3_adjacent"\n'
            "  }\n"
            "]\n\n"
            "If no relevant new companies are found, return an empty array: []"
        )
        try:
            response = _gemini_call(
                settings=settings,
                system_prompt=(
                    "You are a competitive intelligence analyst specialising in "
                    "the recruitment technology industry."
                ),
                user_prompt=prompt,
                max_tokens=2000,
            )
            parsed = _extract_json(response)
            if isinstance(parsed, list):
                all_discovered.extend(parsed)
        except Exception as exc:
            logger.warning(
                "Discovery batch %d failed: %s", start // DISCOVERY_BATCH_SIZE, exc,
            )

    # Dedup by name; skip already-known/pending/rejected.
    seen: dict[str, dict] = {}
    for entry in all_discovered:
        name = (entry.get("company_name") or "").strip()
        if not name or name.lower() in skip_names:
            continue
        seen.setdefault(name.lower(), entry)

    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    return [
        DiscoveredCompetitor(
            name=entry.get("company_name", ""),
            what_they_do=entry.get("what_they_do", ""),
            suggested_tier=entry.get("suggested_tier", "tier_3_adjacent"),
            source_article_url=entry.get("article_url", ""),
            source_article_title=entry.get("article_title", ""),
            discovered_date=today,
        )
        for entry in seen.values()
    ]


# ── Ranking + enrichment (LLM) ──────────────────────────────────────────────

RANK_BATCH_SIZE = 8
ENRICH_BATCH_SIZE = 5

RANK_SYSTEM_PROMPT = """You are scoring how relevant a competitor news event is to Joveo, \
an AI-powered recruitment marketing platform. Use the full 1-10 scale. Be decisive — \
do NOT default to middle scores. Most events should score either low (1-4) or high \
(7-10). Scores of 5-6 should be rare and reserved for genuinely ambiguous cases.

Use these exact anchors:

9-10 — CRITICAL: M&A involving a Tier 1 competitor, major funding round ($20M+), \
a competitor launching a product that directly matches one of Joveo's core \
differentiators (cookieless tracking, full-funnel optimization, AI agents, transparency), \
a Tier 1 competitor winning a marquee account in Joveo's core staffing/RPO segment, \
leadership change at a Tier 1 competitor (new CEO, new CPO).

7-8 — HIGH: Significant product launch by Tier 1 or Tier 2, major partnership \
announcement, expansion into Joveo's geographic markets (especially India), pricing \
model change, ATS platform building native programmatic features, industry analyst \
rankings affecting competitive perception.

5-6 — MODERATE: Notable but not strategic — secondary product updates, minor \
partnerships, smaller customer wins, conference keynotes with substantive announcements.

3-4 — LOW: Generic blog content, standard PR, minor feature updates, routine awards, \
hiring announcements without strategic signal.

1-2 — NEGLIGIBLE: Off-topic content, false positive matches, generic industry \
commentary not specific to the competitor's strategy.

CRITICAL RULES:
- Do NOT default to 5 or 6. Force yourself to commit to a high or low score unless \
the event is genuinely middle-of-the-road.
- The same type of event should score consistently. A funding round is always high. \
A blog post is always low.
- Tier 1 competitors get a slight scoring boost — a Tier 1 product launch scores \
higher than the same launch from a Tier 3 player.
- Read the article content carefully — don't just react to the headline."""


ENRICH_SYSTEM_PROMPT = """You are a senior competitive intelligence analyst embedded \
in Joveo's strategy team. Joveo is an AI-powered recruitment marketing platform \
(MOJO™ engine) that distributes and optimises job ads across job boards, aggregators, \
and paid social. Its core strengths are: platform-agnostic distribution, radical \
transparency, full-funnel optimisation (click → hire), cookieless tracking, and AI \
agents ("Jo"). Primary customers: staffing agencies, RPOs, recruitment marketing \
agencies, large direct employers.

Write a sharp, sales-ready insight in 1-2 sentences. This will be read by a Joveo \
salesperson immediately before a publisher call. Follow these strict rules:

1. The first sentence MUST start with 'Joveo' or a Joveo capability/asset/segment as \
the subject. Do NOT start with the competitor's name.
2. The take must give the salesperson tactical value: what to lead with, what \
objection to anticipate, what counter-positioning to use, or what opportunity to \
exploit.
3. Be specific about which Joveo capability, segment, or positioning is affected.
4. Take a clear stance — THREAT, OPPORTUNITY, or NEUTRAL.
5. No vague language. No 'could,' 'may,' 'might affect.' Be direct and tactical.
6. Reference specific Joveo products (MOJO, Jo AI agents, Unified Analytics, AI \
Career Site Builder, AI Staffing Advisor) and competitor capabilities by name.

Examples (WRONG vs RIGHT):

WRONG: 'This move by Phenom could affect Joveo's positioning in programmatic.'
RIGHT: 'Joveo's career-site differentiation is now under pressure from Phenom's AI \
infrastructure investment. On calls, lead with full-funnel optimization and \
cookieless tracking — capabilities Phenom still cannot match.'

WRONG: 'Appcast launched a new feature that may impact Joveo.'
RIGHT: 'Joveo's transparency pitch just got sharper. Appcast Brand Ads launch \
confirms the bundling shift, but Appcast remains owned by StepStone — hammer the \
independence angle and offer a side-by-side spend transparency demo.'"""


def rank_events(events: list[Event], *, settings: Settings, joveo_context: str) -> None:
    """Score every event in place. Failures leave ``relevance_score=None``."""
    if not events:
        return
    for start in range(0, len(events), RANK_BATCH_SIZE):
        _score_batch(events[start : start + RANK_BATCH_SIZE], settings=settings, joveo_context=joveo_context)


def _score_batch(events: list[Event], *, settings: Settings, joveo_context: str) -> None:
    if not events:
        return
    numbered = "\n\n".join(
        f"[{i}]\n"
        f"Competitor: {e.competitor_name}\n"
        f"Tier: {e.competitor_tier}\n"
        f"Event: {e.title}\n"
        f"Summary: {e.summary}"
        for i, e in enumerate(events)
    )
    user = (
        "Score each of the following competitor events for strategic relevance to "
        "Joveo. Use the scoring anchors in your system prompt.\n\n"
        "IMPORTANT: Use the FULL 1-10 range. Do NOT cluster scores around 5-6.\n\n"
        f"Joveo context:\n{joveo_context}\n\n"
        f"{numbered}\n\n"
        "Respond with ONLY a JSON array, one object per event, in the same order:\n"
        "[\n"
        '  {"index": 0, "score": <1-10>, "reasoning": "<one sentence>"},\n'
        "  ...\n"
        "]"
    )
    try:
        response = _gemini_call(
            settings=settings,
            system_prompt=RANK_SYSTEM_PROMPT,
            user_prompt=user,
            max_tokens=4000,
        )
        results = _extract_json(response)
        if not isinstance(results, list):
            raise ValueError("Ranker returned non-list JSON")
        for item in results:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            score = item.get("score")
            if not isinstance(idx, int) or not (0 <= idx < len(events)):
                continue
            if score is None:
                continue
            try:
                events[idx].relevance_score = float(score)
            except (TypeError, ValueError):
                logger.warning("Invalid score for event %d: %s", idx, score)
    except Exception as exc:
        logger.warning("Scoring batch failed (%s) — events left unscored.", exc)


def enrich_events(events: list[Event], *, settings: Settings, joveo_context: str) -> None:
    """Generate Joveo Take + impact category for each event in place."""
    if not events:
        return
    for start in range(0, len(events), ENRICH_BATCH_SIZE):
        _enrich_batch(events[start : start + ENRICH_BATCH_SIZE], settings=settings, joveo_context=joveo_context)


_INSIGHT_BLOCK = re.compile(r"\[(\d+)\]\s*", re.MULTILINE)
_IMPACT_LINE = re.compile(r"^\s*IMPACT:\s*(THREAT|OPPORTUNITY|NEUTRAL)\b", re.IGNORECASE | re.MULTILINE)
_TAKE_LINE = re.compile(r"^\s*TAKE:\s*(.+?)(?=\n\s*\[\d+\]|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL)


def _enrich_batch(events: list[Event], *, settings: Settings, joveo_context: str) -> None:
    if not events:
        return
    numbered = "\n\n".join(
        f"[{i}]\n"
        f"Competitor: {e.competitor_name} ({e.competitor_tier})\n"
        f"Event: {e.title}\n"
        f"Summary: {e.summary}\n"
        f"Relevance score: {e.relevance_score}/10"
        for i, e in enumerate(events)
    )
    user = (
        "For each competitor event below, produce TWO things:\n\n"
        "A) IMPACT — exactly one of: THREAT, OPPORTUNITY, NEUTRAL.\n"
        "B) TAKE — a 1-2 sentence sales-ready insight that starts with 'Joveo' or a "
        "Joveo capability/asset/segment as the subject. Be tactical and specific.\n\n"
        f"Joveo context:\n{joveo_context}\n\n"
        f"{numbered}\n\n"
        "IMPORTANT: format your response EXACTLY like this, one block per event:\n\n"
        "[0]\nIMPACT: THREAT\nTAKE: Joveo's ... <1-2 sentences>\n\n"
        "[1]\nIMPACT: OPPORTUNITY\nTAKE: Joveo's ... <1-2 sentences>\n\n"
        "Do NOT omit the [number] prefix. Do NOT combine multiple events into one block."
    )
    try:
        response = _gemini_call(
            settings=settings,
            system_prompt=ENRICH_SYSTEM_PROMPT,
            user_prompt=user,
            max_tokens=4000,
        )
        _apply_enrichment_response(response, events)
    except Exception as exc:
        logger.warning(
            "Enrichment batch failed (%s) — %d events have no Joveo Take.",
            exc, len(events),
        )


def _apply_enrichment_response(response: str, events: list[Event]) -> None:
    """Parse the LLM's [N] / IMPACT / TAKE blocks and attach to each event."""
    matches = list(_INSIGHT_BLOCK.finditer(response))
    if not matches:
        logger.warning("Enrichment response had no [N] blocks: %s", response[:120])
        return
    for i, m in enumerate(matches):
        idx = int(m.group(1))
        if not (0 <= idx < len(events)):
            continue
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(response)
        block = response[start:end]
        impact_match = _IMPACT_LINE.search(block)
        take_match = re.search(r"TAKE:\s*(.+)", block, re.IGNORECASE | re.DOTALL)
        if impact_match:
            events[idx].impact = impact_match.group(1).upper()
        if take_match:
            events[idx].joveo_take = re.sub(r"\s+", " ", take_match.group(1)).strip()


# ── Slack delivery ──────────────────────────────────────────────────────────

def post_to_slack_webhook(text: str, *, settings: Settings) -> bool:
    """Post the weekly brief via the existing incoming webhook.

    Same retry shape as Publisher-Intel: exponential backoff (2/4/8s) on
    failure, honours ``Retry-After`` on HTTP 429.
    """
    if not settings.slack_webhook_url:
        logger.error("SLACK_WEBHOOK_URL is not set.")
        return False
    payload = {"text": text, "unfurl_links": False, "unfurl_media": False}
    for attempt in range(1, settings.slack_retries + 1):
        try:
            resp = requests.post(
                settings.slack_webhook_url,
                json=payload,
                timeout=settings.slack_timeout,
            )
            if resp.status_code == 200 and (resp.text == "ok" or resp.ok):
                logger.info("Slack delivered (attempt %d).", attempt)
                return True
            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 2 ** attempt))
                logger.warning(
                    "Slack rate-limited; sleeping %ds (attempt %d/%d).",
                    retry_after, attempt, settings.slack_retries,
                )
                time.sleep(retry_after)
                continue
            logger.warning(
                "Slack HTTP %d: %s (attempt %d/%d).",
                resp.status_code, resp.text[:120], attempt, settings.slack_retries,
            )
        except requests.RequestException as exc:
            logger.warning("Slack request error (attempt %d): %s", attempt, exc)
        if attempt < settings.slack_retries:
            time.sleep(2 ** attempt)
    logger.error("All %d Slack attempts exhausted.", settings.slack_retries)
    return False


def post_to_slack_with_blocks(
    *,
    text: str,
    blocks: list[dict],
    settings: Settings,
) -> dict:
    """Post a message via ``chat.postMessage`` with Block Kit blocks.

    Used for the new-competitor approval messages (the buttons need a real
    Slack App + bot token; the incoming-webhook URL alone won't post blocks).

    Returns the parsed JSON response from Slack so callers can capture the
    ``ts`` (timestamp) if they want to thread/replace the message later.
    """
    if not settings.slack_bot_token:
        logger.error("SLACK_BOT_TOKEN is not set.")
        return {"ok": False, "error": "missing_bot_token"}
    if not settings.slack_channel_id:
        logger.error("SLACK_CHANNEL_ID is not set.")
        return {"ok": False, "error": "missing_channel_id"}

    payload = {
        "channel": settings.slack_channel_id,
        "text": text,
        "blocks": blocks,
        "unfurl_links": False,
        "unfurl_media": False,
    }
    headers = {
        "Authorization": f"Bearer {settings.slack_bot_token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    for attempt in range(1, settings.slack_retries + 1):
        try:
            resp = requests.post(
                SLACK_POST_MESSAGE_URL,
                json=payload,
                headers=headers,
                timeout=settings.slack_timeout,
            )
            data = resp.json() if resp.text else {}
            if resp.status_code == 200 and data.get("ok"):
                logger.info("Slack chat.postMessage delivered (attempt %d).", attempt)
                return data
            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 2 ** attempt))
                logger.warning("Slack rate-limited; sleeping %ds.", retry_after)
                time.sleep(retry_after)
                continue
            logger.warning(
                "Slack chat.postMessage HTTP %d / error %s (attempt %d).",
                resp.status_code, data.get("error"), attempt,
            )
        except requests.RequestException as exc:
            logger.warning("Slack chat.postMessage error (attempt %d): %s", attempt, exc)
        if attempt < settings.slack_retries:
            time.sleep(2 ** attempt)
    logger.error("Slack chat.postMessage exhausted retries.")
    return {"ok": False, "error": "exhausted_retries"}


# ── Google Sheets state ledger ──────────────────────────────────────────────

GOOGLE_SCOPES = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]

SENT_EVENTS_HEADER = ["URL", "Title", "Date", "Score", "Competitor"]
PENDING_HEADER = [
    "Name", "WhatTheyDo", "SuggestedTier",
    "SourceURL", "SourceTitle", "DiscoveredDate",
    "Status", "ActionedAt",
]
APPROVED_HEADER = [
    "Name", "TierKey", "SearchContext", "Domain",
    "Notes", "ApprovedAt", "ApprovedBy",
]


def _service_account_info(settings: Settings) -> dict[str, Any]:
    if settings.google_service_account_json:
        info = json.loads(settings.google_service_account_json)
    else:
        path = REPO_ROOT / "credentials.json"
        if not path.exists():
            raise ValueError(
                "GOOGLE_SERVICE_ACCOUNT_JSON not set and credentials.json not found."
            )
        with path.open(encoding="utf-8") as f:
            info = json.load(f)
    pk = info.get("private_key")
    if isinstance(pk, str):
        info["private_key"] = pk.replace("\\n", "\n")
    return info


def _sheet(settings: Settings) -> gspread.Spreadsheet:
    creds = Credentials.from_service_account_info(
        _service_account_info(settings), scopes=GOOGLE_SCOPES,
    )
    client = gspread.authorize(creds)
    return client.open(settings.google_sheet_name)


def _worksheet(settings: Settings, name: str, header: list[str]):
    """Return a worksheet by name, creating + headering it if missing."""
    sheet = _sheet(settings)
    try:
        return sheet.worksheet(name)
    except WorksheetNotFound:
        logger.info("Creating worksheet '%s' (first run).", name)
        ws = sheet.add_worksheet(title=name, rows=1000, cols=max(2, len(header)))
        ws.append_row(header)
        return ws


# ── Sent-events ledger ──────────────────────────────────────────────────────

def load_sent_events_urls(settings: Settings) -> tuple[set[str], list[str]]:
    """Return ``(sent_urls, sent_titles)`` from the SentEvents tab."""
    try:
        ws = _worksheet(settings, settings.sent_events_worksheet, SENT_EVENTS_HEADER)
        urls = set(ws.col_values(1))
        urls.discard("URL")
        titles = ws.col_values(2)
        if titles and titles[0] == "Title":
            titles = titles[1:]
        return urls, [t for t in titles if t]
    except Exception:
        logger.exception("Failed to load sent-events ledger.")
        return set(), []


def save_sent_events(events: Iterable[Event], *, settings: Settings) -> None:
    try:
        ws = _worksheet(settings, settings.sent_events_worksheet, SENT_EVENTS_HEADER)
        existing = set(ws.col_values(1))
        new_rows = [
            [e.url, e.title, "", str(e.relevance_score or ""), e.competitor_name]
            for e in events
            if e.url and e.url not in existing
        ]
        if new_rows:
            ws.append_rows(new_rows)
            logger.info("Saved %d events to sent-events ledger.", len(new_rows))
    except Exception:
        logger.exception("Failed to save sent events.")


# ── Pending competitors ─────────────────────────────────────────────────────

def load_pending_competitors(settings: Settings) -> list[dict]:
    try:
        ws = _worksheet(settings, settings.pending_competitors_worksheet, PENDING_HEADER)
        return ws.get_all_records()
    except Exception:
        logger.exception("Failed to load pending competitors.")
        return []


def append_pending_competitors(
    discovered: list[DiscoveredCompetitor], *, settings: Settings,
) -> int:
    """Append rows for newly discovered competitors. Returns the count appended.

    Skips names already present in the sheet under any status (so a previously
    rejected competitor can't be re-added by a future discovery run).
    """
    if not discovered:
        return 0
    try:
        ws = _worksheet(settings, settings.pending_competitors_worksheet, PENDING_HEADER)
        existing_names = {n.lower() for n in ws.col_values(1) if n and n != "Name"}
        new_rows = []
        for dc in discovered:
            if dc.name.lower() in existing_names:
                continue
            new_rows.append([
                dc.name,
                dc.what_they_do,
                dc.suggested_tier,
                dc.source_article_url,
                dc.source_article_title,
                dc.discovered_date,
                "pending",
                "",
            ])
        if new_rows:
            ws.append_rows(new_rows)
            logger.info("Appended %d pending competitors.", len(new_rows))
        return len(new_rows)
    except Exception:
        logger.exception("Failed to append pending competitors.")
        return 0


def update_pending_status(
    name: str, status: str, *, settings: Settings,
) -> bool:
    """Set Status (col 7) + ActionedAt (col 8) for a competitor by name."""
    try:
        ws = _worksheet(settings, settings.pending_competitors_worksheet, PENDING_HEADER)
        names = ws.col_values(1)
        for idx, n in enumerate(names, start=1):
            if idx == 1:
                continue  # header
            if n.lower() == name.lower():
                now = datetime.datetime.now(datetime.timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                ws.update_cell(idx, 7, status)
                ws.update_cell(idx, 8, now)
                logger.info("Marked '%s' as %s.", name, status)
                return True
        logger.warning("Pending competitor not found: %s", name)
        return False
    except Exception:
        logger.exception("Failed to update pending status.")
        return False


def get_pending_row(name: str, *, settings: Settings) -> dict | None:
    """Look up a single pending row by name. Returns None if not found."""
    rows = load_pending_competitors(settings)
    for row in rows:
        if (row.get("Name") or "").lower() == name.lower():
            return row
    return None


def names_with_status(statuses: set[str], *, settings: Settings) -> set[str]:
    """All names in the pending sheet whose Status is in ``statuses``."""
    rows = load_pending_competitors(settings)
    return {
        (row.get("Name") or "").lower()
        for row in rows
        if (row.get("Status") or "").lower() in {s.lower() for s in statuses}
        and row.get("Name")
    }


# ── Approved competitors (Vercel-safe persistence) ──────────────────────────

def load_approved_competitors(settings: Settings) -> list[dict[str, Any]]:
    """Return TIERS-shaped company dicts for every approved-via-Slack competitor.

    Each dict matches the structure used in ``competitors.TIERS`` (name, aliases,
    search_context, domain, blog_rss, notes) plus a ``_tier_key`` field so the
    caller can route it into the right tier bucket.
    """
    try:
        ws = _worksheet(settings, settings.approved_competitors_worksheet, APPROVED_HEADER)
        rows = ws.get_all_records()
    except Exception:
        logger.exception("Failed to load approved competitors.")
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        name = (row.get("Name") or "").strip()
        tier_key = (row.get("TierKey") or "").strip()
        if not name or not tier_key:
            continue
        out.append({
            "name": name,
            "aliases": [],
            "search_context": (row.get("SearchContext") or "").strip(),
            "domain": (row.get("Domain") or "").strip(),
            "blog_rss": "",
            "notes": (row.get("Notes") or "").strip(),
            "_tier_key": tier_key,
        })
    return out


def append_approved_competitor(
    *,
    name: str,
    tier_key: str,
    search_context: str,
    domain: str,
    notes: str,
    approved_by: str,
    settings: Settings,
) -> bool:
    """Append one approved competitor. Idempotent on ``Name`` (case-insensitive)."""
    try:
        ws = _worksheet(settings, settings.approved_competitors_worksheet, APPROVED_HEADER)
        existing_names = {n.lower() for n in ws.col_values(1) if n and n != "Name"}
        if name.lower() in existing_names:
            logger.info("Approved competitor '%s' already in sheet; skipping append.", name)
            return True
        now = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        ws.append_row([name, tier_key, search_context, domain, notes, now, approved_by])
        logger.info("Appended approved competitor '%s' to %s.", name, tier_key)
        return True
    except Exception:
        logger.exception("Failed to append approved competitor.")
        return False


# ── Brief formatting ────────────────────────────────────────────────────────

IMPACT_EMOJI = {"THREAT": "🔥", "OPPORTUNITY": "📈", "NEUTRAL": "🧠"}


def format_brief(events: list[Event], *, settings: Settings) -> str:
    """Render the weekly competitive brief in the agreed Slack format.

    Skips competitors with no events (unlike the v1 HTML newsletter that
    rendered all 22). Sources line is hard-coded — Google News RSS is always
    on, GNews is shown only when a key is configured.
    """
    if not events:
        return ""

    # Group events by tier first, then by competitor within each tier.
    # Insertion order of events is preserved (already score-sorted upstream),
    # so the highest-scoring item per competitor renders first.
    by_tier: dict[str, dict[str, list[Event]]] = {}
    for e in events:
        tier = e.competitor_tier or "unmatched"
        by_tier.setdefault(tier, {}).setdefault(e.competitor_name, []).append(e)

    today = datetime.datetime.now(datetime.timezone.utc)
    week_start = today - datetime.timedelta(days=settings.news_lookback_days - 1)
    if week_start.year == today.year:
        date_range = f"{week_start.strftime('%b %d')} – {today.strftime('%b %d, %Y')}"
    else:
        date_range = f"{week_start.strftime('%b %d, %Y')} – {today.strftime('%b %d, %Y')}"

    sources = ["Google News RSS"]
    if settings.gnews_api_key:
        sources.insert(0, "GNews API")

    lines: list[str] = [
        "📡 *Joveo Competitive Intelligence*",
        f"📅 Week of {date_range}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "",
    ]
    total_events = 0
    competitors_with_news: set[str] = set()
    # Iterate in canonical tier order (T1 → T2 → T3), then any leftover bucket.
    tier_order = list(competitors_cfg.NAMED_TIERS) + [
        t for t in by_tier if t not in competitors_cfg.NAMED_TIERS
    ]
    for tier_key in tier_order:
        tier_competitors = by_tier.get(tier_key)
        if not tier_competitors:
            continue
        tier_label = competitors_cfg.TIER_DISPLAY.get(tier_key, tier_key)
        lines.append(f"*{tier_label}*")
        lines.append("")
        for competitor_name, comp_events in tier_competitors.items():
            competitors_with_news.add(competitor_name)
            for e in comp_events:
                total_events += 1
                emoji = IMPACT_EMOJI.get(e.impact, "🧠")
                score_str = f"{e.relevance_score:.0f}" if e.relevance_score is not None else "–"
                lines.append(f"{emoji} *{competitor_name}* · {score_str}/10")
                if e.joveo_take:
                    lines.append(e.joveo_take)
                else:
                    # Fallback when enrichment failed — surface the summary at least.
                    lines.append(f"_{e.summary}_")
                link_text = (e.title or "Read article").replace("|", "-").strip()
                lines.append(f"🔗 <{e.url}|{link_text}>")
                lines.append("")  # blank line between items
    lines.append("━━━━━━━━━━━━━━━━━━")
    lines.append(
        f"📊 _Coverage: {total_events} updates across {len(competitors_with_news)} / 22 competitors_"
    )
    lines.append(f"🔎 _Sources: {', '.join(sources)}_")
    return "\n".join(lines)
