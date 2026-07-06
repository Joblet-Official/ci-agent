"""Slack Block Kit payload builders + signature verification.

Two responsibilities:
  - Build the Block Kit JSON for new-competitor approval messages
    (one section per discovered competitor with 4 buttons each).
  - Verify HMAC signatures on incoming button-click payloads from Slack so
    the /api/slack-interact endpoint can't be spoofed.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

from . import competitors as competitors_cfg
from .services import DiscoveredCompetitor

logger = logging.getLogger(__name__)


# Window for accepting Slack-signed requests (replay protection).
SLACK_TIMESTAMP_TOLERANCE_SECONDS = 60 * 5

# button.value format: "<action>:<tier_key>:<name>"
# action ∈ {"approve", "reject"}; tier_key is "" for reject.
ACTION_DELIMITER = "::"


# ── Approval-message blocks ─────────────────────────────────────────────────

def build_discovery_blocks(discovered: list[DiscoveredCompetitor]) -> tuple[str, list[dict]]:
    """Render one section + actions block per competitor.

    Returns ``(fallback_text, blocks)``. ``fallback_text`` is the plain-text
    string Slack uses for notifications and accessibility readers.
    """
    n = len(discovered)
    fallback = (
        f"🆕 New Competitors Detected — "
        f"{n} {'company' if n == 1 else 'companies'} awaiting approval"
    )

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "🆕 New Competitors Detected"},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*{n}* {'company' if n == 1 else 'companies'} awaiting "
                        "your approval. Click *Approve* to add to the watchlist, "
                        "or *Reject* to permanently skip."
                    ),
                }
            ],
        },
        {"type": "divider"},
    ]

    for dc in discovered:
        blocks.extend(_blocks_for_one(dc))

    return fallback, blocks


def _blocks_for_one(dc: DiscoveredCompetitor) -> list[dict]:
    """Three blocks per competitor: section + context + actions."""
    suggested_label = competitors_cfg.TIER_DISPLAY.get(
        dc.suggested_tier, dc.suggested_tier,
    )
    section_text = (
        f"*{dc.name}*\n"
        f"{dc.what_they_do}\n"
        f"_Suggested: {suggested_label}_"
    )
    context_text = f"📰 Source: <{dc.source_article_url}|{dc.source_article_title}>"

    return [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": section_text},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": context_text}],
        },
        {
            "type": "actions",
            "block_id": f"approve_{_slack_safe(dc.name)}",
            "elements": [
                _button("Approve T1", "primary", _value("approve", "tier_1_direct", dc.name)),
                _button("Approve T2", "primary", _value("approve", "tier_2_close", dc.name)),
                _button("Approve T3", "primary", _value("approve", "tier_3_adjacent", dc.name)),
                _button("Reject", "danger", _value("reject", "", dc.name)),
            ],
        },
        {"type": "divider"},
    ]


def _button(label: str, style: str, value: str) -> dict:
    """One Slack button. ``style`` is 'primary' (green) or 'danger' (red); we
    use plain (no style) implicitly when style is empty."""
    btn: dict[str, Any] = {
        "type": "button",
        "text": {"type": "plain_text", "text": label, "emoji": True},
        "value": value,
        "action_id": f"ci_v2_action_{_slack_safe(value)}",
    }
    if style:
        btn["style"] = style
    return btn


def _value(action: str, tier_key: str, name: str) -> str:
    """Encode action / tier / name into the button value field."""
    return f"{action}{ACTION_DELIMITER}{tier_key}{ACTION_DELIMITER}{name}"


def parse_button_value(value: str) -> tuple[str, str, str]:
    """Inverse of ``_value``. Raises ValueError on malformed input."""
    parts = value.split(ACTION_DELIMITER, 2)
    if len(parts) != 3:
        raise ValueError(f"Malformed button value: {value!r}")
    action, tier_key, name = parts
    if action not in {"approve", "reject"}:
        raise ValueError(f"Unknown action: {action!r}")
    return action, tier_key, name


def _slack_safe(text: str) -> str:
    """Slack action_id must be ≤255 chars and shouldn't contain spaces/quotes."""
    return "".join(c if c.isalnum() else "_" for c in text)[:240]


# ── Confirmation-message helpers ────────────────────────────────────────────

def confirmation_text(action: str, tier_key: str, name: str) -> str:
    """Plain Slack text shown after a button is clicked."""
    if action == "approve":
        tier_label = competitors_cfg.TIER_DISPLAY.get(tier_key, tier_key)
        return f"✅ *{name}* added to *{tier_label}*."
    if action == "reject":
        return f"❌ *{name}* rejected — won't be suggested again."
    return f"⚠️ Unknown action `{action}` on *{name}*."


# ── Signature verification ──────────────────────────────────────────────────

def verify_slack_signature(
    *,
    signing_secret: str,
    timestamp: str,
    raw_body: bytes,
    given_signature: str,
) -> bool:
    """Verify an incoming Slack interactivity request.

    Slack signs every request with HMAC-SHA256 over ``v0:<timestamp>:<body>``.
    See https://api.slack.com/authentication/verifying-requests-from-slack.

    Returns False (with a log line) for any failure mode — missing secret,
    bad timestamp window, or HMAC mismatch.
    """
    if not signing_secret:
        logger.error("SLACK_SIGNING_SECRET is not set — refusing to verify.")
        return False
    if not timestamp or not given_signature:
        logger.warning("Missing Slack signature headers.")
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        logger.warning("Slack timestamp is not an integer: %r", timestamp)
        return False
    if abs(time.time() - ts) > SLACK_TIMESTAMP_TOLERANCE_SECONDS:
        logger.warning(
            "Slack timestamp outside %ds window (drift=%.0fs).",
            SLACK_TIMESTAMP_TOLERANCE_SECONDS, abs(time.time() - ts),
        )
        return False

    base = b"v0:" + timestamp.encode() + b":" + raw_body
    expected = "v0=" + hmac.new(
        signing_secret.encode(), base, hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, given_signature)
