"""End-to-end orchestration of the weekly Competitive Intel run.

Same shape as Publisher-Intel's scheduler:
  - ``run_competitive_intel()``  is callable from both the FastAPI cron handler
    (api/index.py) and the local CLI (brief.py / cli.py).
  - ``main()`` is a thin wrapper kept for backward compat with brief.py.
"""

from __future__ import annotations

import datetime
import logging

from . import competitors as competitors_cfg
from . import configure_logging
from .config import Settings, get_settings
from .services import (
    DiscoveredCompetitor,
    Event,
    RawArticle,
    append_pending_competitors,
    collect_competitor_news,
    deduplicate_news,
    discover_new_competitors,
    enrich_events,
    filter_ledger,
    format_brief,
    load_approved_competitors,
    load_sent_events_urls,
    names_with_status,
    post_to_slack_webhook,
    post_to_slack_with_blocks,
    rank_events,
    save_sent_events,
)
from .slack_blocks import build_discovery_blocks
from config.joveo_context import JOVEO_CONTEXT

logger = logging.getLogger(__name__)


def run_competitive_intel(*, dry_run: bool = False) -> dict:
    """Run the full pipeline. Returns a JSON-serializable status dict.

    ``dry_run=True`` skips all Slack posts and Sheets writes — used by the
    local CLI to preview output without touching state.
    """
    configure_logging()
    settings = get_settings()
    logger.info("Starting Competitive Intel run (dry_run=%s)", dry_run)

    # Merge sheet-approved competitors into the in-memory TIERS. On Vercel
    # this is the only persistence path — competitors.py is read-only there.
    if not dry_run:
        try:
            approved = load_approved_competitors(settings)
            added = competitors_cfg.merge_approved_into_tiers(approved)
            if added:
                logger.info("Merged %d sheet-approved competitor(s) into TIERS.", added)
        except Exception:
            logger.exception("Failed to merge approved competitors; continuing without them.")

    # 1. Collect.
    logger.info("── STAGE 1: COLLECT ──")
    competitor_articles, unmatched = collect_competitor_news(settings)
    matched_total = sum(len(v) for v in competitor_articles.values())
    if matched_total == 0 and not unmatched:
        logger.warning("No articles collected — exiting early.")
        return {"ok": True, "status": "no_articles"}

    # 2. Discover new competitors.
    logger.info("── STAGE 2: DISCOVER ──")
    skip_names = names_with_status({"pending", "approved", "rejected"}, settings=settings) \
        if not dry_run else set()
    discovered = discover_new_competitors(
        unmatched, settings=settings, already_pending_or_rejected=skip_names,
    )
    logger.info("Discovered %d potential new competitors", len(discovered))

    # 3. Deduplicate (per-competitor).
    logger.info("── STAGE 3: DEDUPLICATE + LEDGER FILTER ──")
    sent_urls, sent_titles = (set(), []) if dry_run else load_sent_events_urls(settings)
    raw_events: list[Event] = []
    for competitor_name, articles in competitor_articles.items():
        if not articles:
            continue
        dedup = deduplicate_news(articles, threshold=settings.title_similarity_threshold)
        fresh = filter_ledger(
            dedup, sent_urls, sent_titles,
            threshold=settings.title_similarity_threshold,
        )
        for a in fresh:
            raw_events.append(_article_to_event(a))
    logger.info("Built %d candidate events after dedup + ledger filter", len(raw_events))

    if not raw_events:
        logger.info("No fresh events to surface.")
        return _post_no_updates_brief(settings, discovered, dry_run=dry_run)

    # 4. Rank.
    logger.info("── STAGE 4: RANK ──")
    rank_events(raw_events, settings=settings, joveo_context=JOVEO_CONTEXT)

    # Filter below threshold + cap per competitor.
    kept = _apply_threshold_and_cap(raw_events, settings)
    logger.info(
        "After threshold (≥%.1f) + per-competitor cap (%d): %d events",
        settings.min_relevance_score, settings.max_events_per_competitor, len(kept),
    )

    # 5. Enrich (only the events that survived the cut).
    logger.info("── STAGE 5: ENRICH ──")
    enrich_events(kept, settings=settings, joveo_context=JOVEO_CONTEXT)

    # 6. Format.
    logger.info("── STAGE 6: FORMAT ──")
    brief = format_brief(kept, settings=settings)

    # 7. Distribute.
    logger.info("── STAGE 7: DISTRIBUTE ──")
    if dry_run:
        print("\n" + "=" * 60)
        print("DRY RUN — Slack brief:")
        print("=" * 60)
        print(brief)
        print("=" * 60 + "\n")
        if discovered:
            print(f"Would post approval message for {len(discovered)} new competitor(s):")
            for dc in discovered:
                print(f"  - {dc.name} ({dc.suggested_tier}): {dc.what_they_do}")
        return {
            "ok": True,
            "status": "dry_run",
            "events_in_brief": len(kept),
            "discovered_competitors": len(discovered),
        }

    brief_ok = post_to_slack_webhook(brief, settings=settings) if brief else True

    # Persist sent events only after Slack confirms delivery.
    if brief_ok and brief:
        save_sent_events(kept, settings=settings)

    # 8. New competitor approval message (separate post via bot token).
    discovery_ok = True
    if discovered:
        appended = append_pending_competitors(discovered, settings=settings)
        if appended > 0:
            discovery_ok = _post_discovery_chunked(discovered, settings=settings)
        else:
            logger.info(
                "All %d discovered competitors are already in the pending sheet; "
                "skipping approval message.", len(discovered),
            )

    return {
        "ok": brief_ok and discovery_ok,
        "status": "posted" if brief_ok else "slack_failed",
        "events_in_brief": len(kept),
        "discovered_competitors": len(discovered),
    }


# ── Helpers ─────────────────────────────────────────────────────────────────

# Slack hard-caps Block Kit messages at 50 blocks. build_discovery_blocks emits
# 3 header blocks + 4 per competitor, so 10 per message keeps us at 43 blocks
# with headroom for future tweaks.
_DISCOVERY_CHUNK_SIZE = 10


def _post_discovery_chunked(
    discovered: list[DiscoveredCompetitor], *, settings: Settings,
) -> bool:
    """Post approval messages in chunks so we never exceed Slack's 50-block limit."""
    all_ok = True
    for i in range(0, len(discovered), _DISCOVERY_CHUNK_SIZE):
        chunk = discovered[i:i + _DISCOVERY_CHUNK_SIZE]
        fallback, blocks = build_discovery_blocks(chunk)
        result = post_to_slack_with_blocks(
            text=fallback, blocks=blocks, settings=settings,
        )
        if not result.get("ok"):
            all_ok = False
            logger.warning(
                "Approval message chunk %d failed: %s",
                i // _DISCOVERY_CHUNK_SIZE + 1, result.get("error", "unknown"),
            )
    return all_ok


def _article_to_event(a: RawArticle) -> Event:
    """Wrap a RawArticle as a candidate Event ready for ranking + enrichment."""
    return Event(
        competitor_name=a.matched_competitor,
        competitor_tier=a.competitor_tier,
        title=a.title,
        url=a.url,
        source=a.source,
        summary=a.snippet,
    )


def _apply_threshold_and_cap(events: list[Event], settings: Settings) -> list[Event]:
    """Filter scored events below the threshold; sort hi→lo; cap per competitor.

    Events left unscored (LLM batch failure) are dropped — we don't want to
    surface random items in a sales brief without a relevance signal.
    """
    scored = [e for e in events if e.relevance_score is not None]
    above = [e for e in scored if e.relevance_score >= settings.min_relevance_score]
    above.sort(key=lambda e: -(e.relevance_score or 0))

    capped: list[Event] = []
    counts: dict[str, int] = {}
    for e in above:
        if counts.get(e.competitor_name, 0) >= settings.max_events_per_competitor:
            continue
        counts[e.competitor_name] = counts.get(e.competitor_name, 0) + 1
        capped.append(e)
    return capped


def _post_no_updates_brief(
    settings: Settings,
    discovered: list[DiscoveredCompetitor],
    *,
    dry_run: bool,
) -> dict:
    """Slack-friendly fallback when nothing fresh made it through the pipeline."""
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%A, %d %B %Y")
    message = (
        f"📡 *Joveo Competitive Intelligence* — {today}\n\n"
        "No impactful updates relevant to Joveo were found across the 22 tracked "
        "competitors this week.\n\n"
        "_Sources: Google News RSS, GNews API, HR Dive, Recruiting Daily_"
    )
    if dry_run:
        print("\n" + "=" * 60)
        print("DRY RUN — Slack brief (no updates):")
        print("=" * 60)
        print(message)
        print("=" * 60 + "\n")
        return {"ok": True, "status": "no_updates", "dry_run": True}

    ok = post_to_slack_webhook(message, settings=settings)

    # Even with no events, surface any new competitor candidates so the
    # sales team can act on them (the most valuable signal in a quiet week).
    if discovered:
        appended = append_pending_competitors(discovered, settings=settings)
        if appended > 0:
            _post_discovery_chunked(discovered, settings=settings)

    return {
        "ok": ok,
        "status": "no_updates",
        "events_in_brief": 0,
        "discovered_competitors": len(discovered),
    }


def main() -> None:
    """Backward-compat entrypoint for brief.py."""
    run_competitive_intel()
