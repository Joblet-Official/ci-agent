"""Typed application settings backed by environment variables / .env file."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # ── External APIs ────────────────────────────────────────────────────────
    slack_webhook_url: str = ""           # Brief delivery (existing Publisher-Intel webhook)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash-lite"

    # ── Slack App (interactivity / approval buttons) ─────────────────────────
    # Reuse the SAME Slack App that powers Publisher-Intel — just add scopes
    # + interactivity URL. See README for the one-time setup steps.
    slack_bot_token: str = ""             # xoxb-... — required for chat.postMessage with blocks
    slack_signing_secret: str = ""        # Used to verify button-click payloads from Slack
    slack_channel_id: str = ""            # Where the bot posts approval messages

    # Optional supplementary news sources
    gnews_api_key: str = ""
    newsapi_key: str = ""

    # ── Google Sheets state ledger ───────────────────────────────────────────
    google_service_account_json: str = ""
    google_sheet_name: str = "Joveo Intel Logs"
    sent_events_worksheet: str = "CIv2-SentEvents"
    pending_competitors_worksheet: str = "CIv2-PendingCompetitors"
    approved_competitors_worksheet: str = "CIv2-ApprovedCompetitors"

    # ── News collection ──────────────────────────────────────────────────────
    news_lookback_days: int = 7
    google_news_max_results: int = 5
    title_similarity_threshold: float = 0.75

    # ── Slack delivery (exponential backoff: 2, 4, 8s between retries) ───────
    slack_retries: int = 3
    slack_timeout: int = 20

    # ── Pipeline knobs ───────────────────────────────────────────────────────
    # Drop events scoring below this (anchored 1-10 scale; 5-6 is MODERATE).
    min_relevance_score: float = 5.0
    # Cap PER COMPETITOR — keeps a chatty competitor from hijacking the brief.
    max_events_per_competitor: int = 3

    # Optional bearer token guarding /api/cron
    cron_secret: str = ""

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
