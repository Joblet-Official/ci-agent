"""Typed CLI for the Joveo Competitive Intelligence Agent.

Subcommands:
  python cli.py run [--dry-run]
      Run the full weekly pipeline. ``--dry-run`` skips Slack posts and
      Sheets writes; the brief is printed to the console instead.

  python cli.py review-competitors
      Fallback CLI approval flow when the Slack interactivity endpoint is
      unavailable (e.g. before the Slack App is wired up). Walks every
      pending competitor and lets you approve/reject from the terminal.

  python cli.py schedule
      Print the 22 tracked competitors + the next scheduled cron tick.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import sys

# Make app/ importable when running ``python cli.py`` from anywhere.
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))


def _print_json(d: dict) -> None:
    print(json.dumps(d, indent=2, default=str))


# ── Subcommands ─────────────────────────────────────────────────────────────

def cmd_run(args: argparse.Namespace) -> int:
    from app.scheduler import run_competitive_intel
    result = run_competitive_intel(dry_run=args.dry_run)
    _print_json(result)
    return 0 if result.get("ok") else 1


def cmd_schedule(_args: argparse.Namespace) -> int:
    from app import competitors as cc
    today = datetime.date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    next_monday = today + datetime.timedelta(days=days_until_monday)
    by_tier = cc.companies_by_tier()
    _print_json({
        "next_run_date": next_monday.isoformat(),
        "next_run_utc": "Monday 03:30 UTC (09:00 IST)",
        "tier_1_direct": by_tier.get("tier_1_direct", []),
        "tier_2_close": by_tier.get("tier_2_close", []),
        "tier_3_adjacent": by_tier.get("tier_3_adjacent", []),
        "total_competitors": sum(len(v) for v in by_tier.values()),
    })
    return 0


def cmd_review(_args: argparse.Namespace) -> int:
    """Fallback CLI approval — same intent as the Slack buttons.

    Reads pending rows from the sheet, prompts the operator for each one,
    rewrites ``app/competitors.py`` for approvals, flips ``Status`` for both.
    """
    from app import competitors as cc
    from app.config import get_settings
    from app.services import (
        load_pending_competitors,
        update_pending_status,
    )

    settings = get_settings()
    rows = [r for r in load_pending_competitors(settings) if (r.get("Status") or "").lower() == "pending"]
    if not rows:
        print("\n  No pending competitors to review. All caught up!\n")
        return 0

    print()
    print("  " + "=" * 58)
    print(f"   COMPETITOR REVIEW — {len(rows)} pending")
    print("  " + "=" * 58)

    tier_choices = {
        "1": "tier_1_direct",
        "2": "tier_2_close",
        "3": "tier_3_adjacent",
    }
    suggested_num = {"tier_1_direct": "1", "tier_2_close": "2", "tier_3_adjacent": "3"}

    tiers_working = copy.deepcopy(cc.TIERS)
    approved = rejected = skipped = 0

    for i, row in enumerate(rows, start=1):
        name = row.get("Name", "Unknown")
        what = row.get("WhatTheyDo", "")
        suggested = row.get("SuggestedTier", "tier_3_adjacent")
        url = row.get("SourceURL", "")
        title = row.get("SourceTitle", "")
        date = row.get("DiscoveredDate", "")
        suggested_label = cc.TIER_DISPLAY.get(suggested, suggested)

        print()
        print(f"  [{i}/{len(rows)}] \033[1m{name}\033[0m")
        print(f"   {what}")
        if title:
            print(f"   Source: {title}")
        if url:
            print(f"   URL:    {url}")
        print(f"   Suggested: {suggested_label}  |  Discovered: {date}")
        print()

        while True:
            choice = input(
                "   [a]pprove / [r]eject / [s]kip / [q]uit: "
            ).strip().lower()
            if choice in {"a", "r", "s", "q"}:
                break
            print("   Enter a, r, s, or q.")

        if choice == "q":
            print(f"\n   Exiting. {len(rows) - i + 1} competitor(s) still pending.\n")
            break
        if choice == "s":
            skipped += 1
            continue
        if choice == "r":
            update_pending_status(name, "rejected", settings=settings)
            rejected += 1
            print(f"   ❌ {name} rejected")
            continue
        # approve
        while True:
            tier_input = input(
                f"   Choose tier 1/2/3 (suggested {suggested_num.get(suggested, '3')}): "
            ).strip() or suggested_num.get(suggested, "3")
            if tier_input in tier_choices:
                break
            print("   Enter 1, 2, or 3.")
        tier_key = tier_choices[tier_input]
        new_company = {
            "name": name,
            "aliases": [],
            "search_context": cc.default_search_context_for_tier(tier_key),
            "domain": "",
            "blog_rss": "",
            "notes": f"Discovered {date}. {what}".strip(),
        }
        tiers_working[tier_key].setdefault("companies", []).append(new_company)
        update_pending_status(name, "approved", settings=settings)
        approved += 1
        print(f"   ✅ {name} added to {cc.TIER_DISPLAY.get(tier_key, tier_key)}")

    if approved:
        cc.save_competitors(tiers=tiers_working)
        print(f"\n   Wrote {approved} new competitor(s) to app/competitors.py.")
    print(f"\n   Approved: {approved}  Rejected: {rejected}  Skipped: {skipped}\n")
    return 0


# ── Argparse ────────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Joveo Competitive Intelligence Agent — local CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="Run the weekly pipeline.")
    run.add_argument(
        "--dry-run", action="store_true",
        help="Print to console; skip Slack posts and Sheets writes.",
    )
    run.set_defaults(func=cmd_run)

    sched = sub.add_parser("schedule", help="Print the watchlist + next cron tick.")
    sched.set_defaults(func=cmd_schedule)

    review = sub.add_parser(
        "review-competitors",
        help="Fallback CLI approval flow when Slack buttons aren't wired up.",
    )
    review.set_defaults(func=cmd_review)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
