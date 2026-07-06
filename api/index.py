"""Vercel Python entrypoint — FastAPI app exposing all HTTP routes.

Routes:
  GET  /api/health             Uptime probe.
  GET  /api/schedule           The 22 tracked competitors + next Monday cron tick.
  GET/POST /api/cron           Trigger the weekly pipeline. Optional Bearer auth.
  POST /api/slack-interact     Receives Slack button-click payloads.

The Slack interactivity route MUST verify the HMAC signature on every request
using ``SLACK_SIGNING_SECRET`` so an attacker can't spoof button clicks and
mutate competitors.py.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import sys
from typing import Optional
from urllib.parse import parse_qs

# Make the app/ package importable when this file lives under api/.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app import competitors as competitors_cfg  # noqa: E402
from app import configure_logging  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.scheduler import run_competitive_intel  # noqa: E402
from app.services import (  # noqa: E402
    append_approved_competitor,
    get_pending_row,
    update_pending_status,
)
from app.slack_blocks import (  # noqa: E402
    confirmation_text,
    parse_button_value,
    verify_slack_signature,
)

configure_logging()
logger = logging.getLogger(__name__)

app = FastAPI(title="Joveo Competitive Intelligence Agent")


# ── Health + schedule probes ────────────────────────────────────────────────

@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "joveo-ci-agent-v2",
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


@app.get("/api/schedule")
def schedule() -> dict:
    today = datetime.date.today()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    next_monday = today + datetime.timedelta(days=days_until_monday)
    by_tier = competitors_cfg.companies_by_tier()
    return {
        "next_run_date": next_monday.isoformat(),
        "next_run_utc": "Monday 03:30 UTC (09:00 IST)",
        "tier_1_direct": by_tier.get("tier_1_direct", []),
        "tier_2_close": by_tier.get("tier_2_close", []),
        "tier_3_adjacent": by_tier.get("tier_3_adjacent", []),
        "total_competitors": sum(len(v) for v in by_tier.values()),
    }


# ── Weekly cron ─────────────────────────────────────────────────────────────

@app.api_route("/api/cron", methods=["GET", "POST"])
def cron(authorization: Optional[str] = Header(default=None)) -> dict:
    settings = get_settings()

    # Optional bearer-token auth: only enforced if CRON_SECRET is configured.
    if settings.cron_secret:
        expected = f"Bearer {settings.cron_secret}"
        if authorization != expected:
            raise HTTPException(status_code=401, detail="Unauthorized")

    # Pre-flight: surface misconfiguration as 503 so Vercel logs are obvious
    # instead of a runtime crash mid-pipeline.
    missing: list[str] = []
    if not settings.gemini_api_key:
        missing.append("GEMINI_API_KEY")
    if not settings.slack_webhook_url:
        missing.append("SLACK_WEBHOOK_URL")
    if missing:
        raise HTTPException(
            status_code=503,
            detail=f"Missing required configuration: {', '.join(missing)}",
        )

    try:
        return run_competitive_intel()
    except Exception as exc:
        logger.exception("Cron run failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ── Slack interactivity ─────────────────────────────────────────────────────

@app.post("/api/slack-interact")
async def slack_interact(request: Request) -> JSONResponse:
    """Receive a Slack button-click payload and apply the action.

    Slack POSTs a form-urlencoded body with a single ``payload`` field that
    contains the JSON. Requests are signed with HMAC-SHA256 over the raw body.
    """
    settings = get_settings()
    raw_body = await request.body()
    timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
    signature = request.headers.get("X-Slack-Signature", "")

    if not verify_slack_signature(
        signing_secret=settings.slack_signing_secret,
        timestamp=timestamp,
        raw_body=raw_body,
        given_signature=signature,
    ):
        logger.warning("Slack signature verification failed.")
        raise HTTPException(status_code=401, detail="Invalid Slack signature")

    # Slack sends application/x-www-form-urlencoded with one "payload" field.
    parsed = parse_qs(raw_body.decode("utf-8"))
    payload_field = parsed.get("payload", [""])[0]
    if not payload_field:
        raise HTTPException(status_code=400, detail="No payload")
    try:
        payload = json.loads(payload_field)
    except json.JSONDecodeError as exc:
        logger.warning("Slack payload not JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Bad payload") from exc

    actions = payload.get("actions") or []
    if not actions:
        # Nothing to do — Slack sometimes pings just to verify the URL.
        return JSONResponse({"ok": True})

    button_value = actions[0].get("value", "")
    try:
        action, tier_key, name = parse_button_value(button_value)
    except ValueError as exc:
        logger.warning("Bad button value %r: %s", button_value, exc)
        return JSONResponse({"text": "⚠️ Invalid action payload."})

    user = (payload.get("user") or {}).get("username") or "(unknown)"
    logger.info("Slack action: %s %s by %s", action, name, user)

    # Idempotency: if this competitor is already approved/rejected, no-op.
    row = get_pending_row(name, settings=settings)
    if row and (row.get("Status") or "").lower() in {"approved", "rejected"}:
        return JSONResponse({
            "replace_original": False,
            "text": (
                f"_Already actioned by a previous click: {name} → "
                f"{row.get('Status')}_"
            ),
        })

    if action == "approve":
        if tier_key not in competitors_cfg.NAMED_TIERS:
            return JSONResponse({"text": f"⚠️ Unknown tier `{tier_key}`."})
        # Persist to Google Sheets — Vercel's filesystem is read-only, so the
        # CIv2-ApprovedCompetitors tab is the only durable home for new
        # competitors added through Slack. The cron handler merges this tab
        # into the in-memory TIERS dict at the start of every run.
        notes = (
            f"Discovered {row.get('DiscoveredDate', '?') if row else '?'}. "
            f"{row.get('WhatTheyDo', '') if row else ''}"
        ).strip()
        ok = append_approved_competitor(
            name=name,
            tier_key=tier_key,
            search_context=competitors_cfg.default_search_context_for_tier(tier_key),
            domain=_extract_domain(row.get("SourceURL", "") if row else ""),
            notes=notes,
            approved_by=user,
            settings=settings,
        )
        if not ok:
            return JSONResponse({"text": f"⚠️ Failed to persist approval for {name}."})
        update_pending_status(name, "approved", settings=settings)
        return JSONResponse({
            "replace_original": False,
            "text": confirmation_text(action, tier_key, name),
        })

    if action == "reject":
        update_pending_status(name, "rejected", settings=settings)
        return JSONResponse({
            "replace_original": False,
            "text": confirmation_text(action, tier_key, name),
        })

    return JSONResponse({"text": f"⚠️ Unknown action `{action}`."})


def _extract_domain(url: str) -> str:
    try:
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""
