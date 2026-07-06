"""Joveo positioning document — used as context inside Gemini prompts.

Used by the ranker (to score events) and the enricher (to write Joveo-first
sales takes). Plain prose — only contract is that ``JOVEO_CONTEXT`` exposes
the full text as a single string.
"""

from __future__ import annotations

JOVEO_CONTEXT: str = """\
# Joveo — Company Context for Competitive Intelligence

## Company Overview

Joveo is an AI-powered recruitment marketing platform founded in 2017 by Kshitij Jain (KJ). The company name comes from "Job to Everyone" — the founding mission. Headquartered in Menlo Park, California with a large engineering and operations team in Hyderabad, India. Team of 250-400+ people.

KJ previously founded MoBolt (apply optimization technology acquired by Indeed in 2014) and worked at Monster Worldwide leading product management for Asia Pacific and cross-border sales for Eastern Europe, APAC, Middle East, and Africa.

## Funding and Scale

- Series A: $5M (February 2018) from Nexus Venture Partners
- Total funding: ~$17M (per PitchBook, includes additional rounds not publicly detailed)
- Additional investor: Waveform Ventures
- Revenue: ~$16.2M (per Getlatka); ₹67.7Cr as of March 2025 (per Tracxn)
- Powering millions of jobs daily
- Acquisition: Acquired Ripple

## Key Leadership

- **Kshitij Jain (KJ)** — Founder & CEO. 20+ years in recruitment marketing. Ex-Indeed (via MoBolt acquisition), ex-Monster Worldwide.
- **Vikrant Rohatgi** — Chief Business Officer. Drives operational excellence, finance, fundraising, investor relations. Ex-KPMG Lower Gulf, ex-EY.
- **Yazad Dalal** — Global new business and strategic growth. 20+ years international business experience. Ex-Accenture (Technology and Innovation group).
- **Cindy Songné** — Leads advertising agency partnerships. 20+ years in talent acquisition and recruitment technology.
- **Heather van Werkhooven** — Sr. Director, Content and Thought Leadership.

## Product Suite

### MOJO™ Platform (Core)
AI-powered recruitment marketing platform that automates job ad distribution and optimization. Uses ML to dynamically allocate budget across hundreds of job boards, aggregators, social media, search engines, and paid social channels. Key capabilities:
- Real-time bidding and budget optimization at both macro (roles/markets) and micro (individual job) levels
- Cookieless tracking via proprietary digital fingerprinting technology
- Full-funnel optimization: click → application → shortlist → hire (not just CPC or CPA)
- 360° analytics dashboard with predictive analytics
- Job slot rotation and 100% utilization management
- Integration with major ATS platforms

### Jo — AI Agent Suite
Branded AI agent that handles multiple recruitment marketing functions:
- **Programmatic Ad Buying:** Autonomous campaign management across job boards, social, search, display. Publisher selection, bid management, budget allocation all AI-driven.
- **Social & Search Advertising:** Reaches passive candidates on Google, Facebook, Instagram, and other platforms where they spend time.
- **AI Career Site Builder** (launched June 2025): Prompt-based CMS purpose-built for recruiting. Drag-and-drop widgets, ATS/CRM integration, personalized job listings, SEO/GEO optimized. Inergroup reported 160% jump in candidate applications after switching.
- **Conversational AI / Chatbot:** 24/7 candidate engagement, interview scheduling, in-chat application process (launched September 2024). Claims 100% more completed applications delivered to ATS.
- **CRM & Candidate Engagement:** Automated personalized email/SMS sequences, talent database reactivation, A/B testing.
- **Unified Analytics** (launched July 2024): Single dashboard combining insights across all recruitment marketing sources — first platform to do this.

### AI Staffing Advisor (launched December 2025)
Predictive analytics and intelligence platform purpose-built for staffing firms. Described as "staffing superintelligence." Aimed at Joveo's core staffing agency customer segment.

### Integrations
- **Workday:** Design Approved Integration (January 2026)
- **iCIMS:** Marketplace partner, formal integration
- Multiple other ATS platforms supported

## Key Differentiators (How Joveo Positions Against Competitors)

1. **Platform-agnostic and channel-agnostic:** Not owned by a job board or agency. Independent. Can objectively optimize across all channels without bias toward any publisher.

2. **Radical transparency:** Clients see where every single dollar goes, including inside Joveo's own job ad exchange. Other programmatic platforms (especially those owned by job boards) obscure spend allocation.

3. **Full-funnel optimization:** Optimizes from click all the way to hire, not just CPC or apply. Can ingest full-funnel data from ATS (which applicants were interviewed, hired) and use that to optimize campaigns toward quality outcomes.

4. **Cookieless tracking:** Proprietary digital fingerprinting technology. Prepared for post-cookie world where competitors relying on cookies will lose tracking capability.

5. **AI agents (Jo):** Beyond just programmatic — handles career sites, conversational apply, candidate engagement, analytics. More comprehensive than most competitors who only do ad distribution.

6. **Global capability:** Distributes jobs worldwide across hundreds of channels. Strong presence in both US and India. Multi-currency, multi-market.

## Primary Customer Segments

- **Staffing agencies and RPOs** — core segment
- **Recruitment marketing agencies** — manage media buying for their clients
- **Large direct employers (enterprise)** — G2 shows 44% enterprise, 33% mid-market
- **High-volume hiring organizations**

## Market Position and Recognition

- G2: Leader-adjacent, rated "Easiest to Use" and "Top Trending" in Programmatic Job Advertising. 4.8/5 with 107 reviews.
- Recognized in Fosway's 2025 AI Market Assessment for Talent Acquisition
- Capterra listed, well-reviewed

## What Makes a Competitive Update Highly Relevant to Joveo

Score HIGHER if the update involves:
1. A competitor launching features that match or exceed Joveo's differentiators (transparency, full-funnel optimization, cookieless tracking, AI agents, career site building)
2. A competitor winning or targeting Joveo's core customer segments (staffing, RPO, recruitment agencies)
3. M&A activity that creates a stronger combined competitor
4. A competitor raising significant funding (signals investment in growth)
5. A competitor expanding into Joveo's geographic markets (especially India, or new global markets)
6. ATS/HCM platforms building native programmatic features (reduces need for standalone platforms like Joveo)
7. Pricing model changes that undercut or challenge Joveo's model
8. Major customer wins/losses involving companies in Joveo's target segments
9. Integration partnerships with ATS platforms Joveo also integrates with (iCIMS, Workday, etc.)
10. Industry awards, analyst rankings, or G2/Capterra movements that affect competitive perception
11. Competitors launching career site builders, conversational AI, or unified analytics (direct feature competition)
12. Competitors launching staffing-specific intelligence tools (competes with AI Staffing Advisor)

Score LOWER if the update is:
- Generic marketing content or blog posts with no real news
- Minor UI/UX updates with no strategic significance
- Job postings by the competitor (unless they reveal a strategic shift, e.g., hiring 20 ML engineers)
- Routine conference sponsorships or speaking engagements

## Recent Joveo Timeline (for context in analysis)

| Date | Event |
|------|-------|
| Jul 2024 | Unified Analytics launched — first platform combining insights across all recruitment marketing sources |
| Sep 2024 | Conversational AI Recruiting Assistant launched with complete in-chat application process |
| Dec 2025 | AI Staffing Advisor launched — predictive analytics platform for staffing firms |
| Jan 2026 | Workday Design Approved Integration announced |
| May 2025 | Unveiled autonomous AI agents for recruitment marketing at UNLEASH America |
| Jun 2025 | AI Career Site Builder launched — prompt-based CMS purpose-built for recruiting |
"""
