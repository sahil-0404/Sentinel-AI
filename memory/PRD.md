# SentinelAI — Enterprise Operations Copilot · PRD

## Problem statement (verbatim)
Build SentinelAI, an enterprise-grade AI Operations Copilot comparable to Microsoft Security Copilot, Linear, Notion AI, Datadog, ServiceNow. Hackathon-ready, production-quality UI. Modules: Landing, Login, Register, Dashboard, AI Copilot, Incident Intelligence (primary), Historical Resolution Engine (USP), Knowledge Base, Document Intelligence, Analytics, Organization, Notifications, Settings.

## Team
**Team Hack** — Anu · Aravind · Narendar · Sahil

## Architecture
- Frontend: React 19 + JS (CRA + craco) + Tailwind v3 + shadcn primitives + Framer Motion + Recharts + Lucide.
- Backend: FastAPI + Motor (MongoDB async) + JWT auth (bcrypt) + emergentintegrations (LLM) + SSE + WebSockets + pypdf/python-docx/openpyxl.
- LLM: GPT-5.2 via Emergent Universal Key; graceful JSON fallback when key/model unavailable.

## User personas
- SRE / On-call engineer — fast triage, RCA, historical matches.
- Engineering Manager — KPIs, MTTR, dept performance.
- Security Analyst — incidents, risk, audit.
- Support / Knowledge Worker — KB Q&A, doc intelligence.
- Executives — Executive reports, exec summaries.

## Implemented
### Iteration 1 (Jan 27 2026)
- JWT auth + seeded admin.
- Incidents CRUD + filters + timeline + Historical Resolution + report export.
- AI Copilot (multi-session, suggested prompts, copy/regen, ⌘K palette).
- Knowledge Base + AI Q&A.
- Document Intelligence (text-only).
- Analytics dashboard + Organization, Notifications, Settings.
- Landing page + design system "Enterprise Noir".

### Iteration 2
- **Real SSE streaming** for Copilot (GPT-5.2 token-by-token).
- **PDF/DOCX/XLSX parsing** in Documents.
- **Connectors** (PagerDuty/Slack/Jira/GitHub/Datadog/ServiceNow).
- **WebSocket live activity** broadcast (`/api/ws/activity`).

### Iteration 3 (Hackathon final)
- **Enterprise Memory Engine** (flagship) — `GET /api/incidents/{id}/memory` aggregates similar incidents + related KB + related docs + recommended fix + ETA + success rate + engineers. Bound to a stunning panel on incident detail with one-click "Apply this fix".
- **Structured RCA** — `POST /api/incidents/{id}/rca-structured` returns JSON: problem_summary, affected_services, timeline_summary, possible_causes (likelihood+evidence), suggested_resolution, preventive_actions, confidence, ETA, executive_summary. Rendered as a professional collapsible RCA panel with Markdown download + Executive report.
- **Incident Heatmap** — 7×24 grid on dashboard, animated cells.
- **Document Insights** — keywords, named entities, auto-tags, sentiment, confidence, related incidents (per uploaded doc).
- **Copilot Suggested Actions** — chips emitted after each reply (summarize / investigate / notify / automate / escalate).
- **Team Hack branding** — sidebar + login + landing footer credit.
- **Removed inline Emergent badge/PostHog from index.html.**

## Quality
- **51/51 backend pytest passing** (25 iter-1 regression + 11 iter-2 + 15 iter-3). All frontend flagship flows verified visually.
- All interactive elements have `data-testid` attributes.

## Backlog / P1
- Stop generation fully aborts + persists partial SSE stream.
- Real outbound connector calls (post to Slack, create Jira ticket from "Apply this fix").
- Refactor `server.py` (~1080 lines) into routers.
- Replace heuristic similarity with embedding-based vector search.
- Heatmap label `synthetic_fill` flag in response + tooltip.

## Backlog / P2
- SSO/SAML + RBAC matrix.
- Public Status Page generated from incidents.
- Custom dashboards & saved views.
- Cohort analytics.
- Voice input wired to Whisper.

## Demo creds
`admin@sentinelai.io` / `Sentinel@2026`
