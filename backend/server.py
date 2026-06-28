# -*- coding: utf-8 -*-
# @Author: Your name
# @Date:   2026-06-27 00:45:14
# @Last Modified by:   Your name
# @Last Modified time: 2026-06-28 16:20:38
"""SentinelAI - Enterprise Operations Copilot - Backend (FastAPI + MongoDB)."""
from urllib import response
from xml.parsers.expat import model

from click import prompt
from xml.parsers.expat import model
from click import prompt

from fastapi import FastAPI, APIRouter, HTTPException, Depends, Header, UploadFile, File, Form, WebSocket, WebSocketDisconnect, Query
from fastapi.responses import StreamingResponse
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Literal, Dict, Any, Set
from datetime import datetime, timezone, timedelta
import copy, os, uuid, logging, asyncio, json, bcrypt, jwt, random, io, re

try:
    from motor.motor_asyncio import AsyncIOMotorClient
except Exception:  # pragma: no cover - fallback for local dev environments
    AsyncIOMotorClient = None

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# ---------------- Config ----------------
MONGO_URL = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
DB_NAME = os.environ.get("DB_NAME", "sentinelai")
JWT_SECRET = os.environ.get("JWT_SECRET", "local-dev-secret")
JWT_ALGO = os.environ.get("JWT_ALGO", "HS256")
JWT_EXP_HOURS = int(os.environ.get("JWT_EXP_HOURS", "168"))
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openai")
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-5.2")
SEED_ADMIN_EMAIL = os.environ.get("SEED_ADMIN_EMAIL", "admin@sentinelai.io")
SEED_ADMIN_PASSWORD = os.environ.get("SEED_ADMIN_PASSWORD", "Sentinel@2026")

class MemoryQuery:
    def __init__(self, collection, query, projection):
        self.collection = collection
        self.query = query
        self.projection = projection
        self.sort_key = None
        self.sort_reverse = False
        self.limit_value = None
        self.skip_value = 0
        self._aiter_values = None
        self._aiter_index = 0

    def sort(self, key, direction=1):
        self.sort_key = key
        self.sort_reverse = direction != 1
        return self

    def limit(self, value):
        self.limit_value = value
        return self

    def skip(self, value):
        self.skip_value = value
        return self

    async def to_list(self, limit=None):
        docs = [d for d in self.collection._docs if _matches_query(d, self.query)]
        if self.sort_key:
            docs = sorted(docs, key=lambda d: d.get(self.sort_key) or "", reverse=self.sort_reverse)
        if self.skip_value:
            docs = docs[self.skip_value:]
        if self.limit_value is not None:
            docs = docs[:self.limit_value]
        elif limit is not None:
            docs = docs[:limit]
        return [self.collection._project(d, self.projection) for d in docs]

    def __aiter__(self):
        self._aiter_values = None
        self._aiter_index = 0
        return self

    async def __anext__(self):
        if self._aiter_values is None:
            self._aiter_values = await self.to_list()
        if self._aiter_index >= len(self._aiter_values):
            raise StopAsyncIteration
        item = self._aiter_values[self._aiter_index]
        self._aiter_index += 1
        return item

class MemoryAggregate:
    def __init__(self, collection, pipeline):
        self.collection = collection
        self.pipeline = pipeline

    async def to_list(self, limit=None):
        docs = list(self.collection._docs)
        for stage in self.pipeline:
            if "$match" in stage:
                docs = [d for d in docs if _matches_query(d, stage["$match"])]
            elif "$sort" in stage:
                sort_field, sort_dir = next(iter(stage["$sort"].items()))
                docs = sorted(docs, key=lambda d: d.get(sort_field) or "", reverse=sort_dir != 1)
            elif "$group" in stage:
                group_spec = stage["$group"]
                group_key = group_spec.get("_id")
                if isinstance(group_key, str) and group_key.startswith("$"):
                    group_key = group_key[1:]
                grouped = {}
                for d in docs:
                    key = d.get(group_key) if group_key else None
                    if key not in grouped:
                        grouped[key] = {"_id": key}
                    bucket = grouped[key]
                    for out_key, expr in group_spec.items():
                        if out_key == "_id":
                            continue
                        if isinstance(expr, dict):
                            if "$first" in expr:
                                field = expr["$first"]
                                if field.startswith("$"):
                                    field = field[1:]
                                bucket[out_key] = d.get(field)
                            elif "$last" in expr:
                                field = expr["$last"]
                                if field.startswith("$"):
                                    field = field[1:]
                                bucket[out_key] = d.get(field)
                            elif "$sum" in expr:
                                bucket[out_key] = bucket.get(out_key, 0) + 1
                        elif isinstance(expr, (int, float)):
                            bucket[out_key] = expr
                docs = list(grouped.values())
            elif "$limit" in stage:
                docs = docs[: stage["$limit"]]
        if limit is not None:
            docs = docs[:limit]
        return [copy.deepcopy(d) for d in docs]

class MemoryCollection:
    def __init__(self, name):
        self.name = name
        self._docs = []

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        out = {}
        include_fields = {k for k, v in projection.items() if v not in (0, False)}
        exclude_fields = {k for k, v in projection.items() if v in (0, False)}
        if include_fields:
            for key, value in doc.items():
                if key == "_id" and projection.get("_id", 1) == 0:
                    continue
                if key in include_fields:
                    out[key] = copy.deepcopy(value)
        else:
            for key, value in doc.items():
                if key == "_id" and projection.get("_id", 1) == 0:
                    continue
                if key in exclude_fields:
                    continue
                out[key] = copy.deepcopy(value)
        return out

    async def insert_one(self, doc):
        self._docs.append(copy.deepcopy(doc))
        return None

    async def insert_many(self, docs):
        self._docs.extend(copy.deepcopy(d) for d in docs)
        return None

    async def find_one(self, query=None, projection=None):
        docs = [d for d in self._docs if _matches_query(d, query or {})]
        if not docs:
            return None
        return self._project(docs[0], projection)

    def find(self, query=None, projection=None):
        return MemoryQuery(self, query or {}, projection or {})

    async def update_one(self, query, update, upsert=False):
        for doc in self._docs:
            if _matches_query(doc, query):
                if "$set" in update:
                    for key, value in update["$set"].items():
                        doc[key] = copy.deepcopy(value)
                if "$inc" in update:
                    for key, value in update["$inc"].items():
                        doc[key] = doc.get(key, 0) + value
                return None
        if upsert:
            self._docs.append(copy.deepcopy(query))
        return None

    async def delete_many(self, query=None):
        self._docs = [d for d in self._docs if not _matches_query(d, query or {})]
        return None

    async def count_documents(self, query=None):
        return len([d for d in self._docs if _matches_query(d, query or {})])

    async def aggregate(self, pipeline):
        return MemoryAggregate(self, pipeline)

class MemoryDatabase:
    def __init__(self):
        self._collections = {}

    def __getattr__(self, name):
        if name not in self._collections:
            self._collections[name] = MemoryCollection(name)
        return self._collections[name]

    def __getitem__(self, name):
        return self.__getattr__(name)


def _matches_query(doc, query):
    if not query:
        return True
    if not isinstance(query, dict):
        return False
    for key, value in query.items():
        if key == "$or":
            if not any(_matches_query(doc, clause) for clause in value):
                return False
            continue
        if key == "$ne":
            continue
        if key == "$in":
            continue
        if key == "$regex":
            continue
        if isinstance(value, dict):
            if "$regex" in value:
                pattern = value["$regex"]
                flags = value.get("$options", "")
                if not re.search(pattern, str(doc.get(key, "")), flags=re.IGNORECASE if "i" in flags else 0):
                    return False
            elif "$in" in value:
                if doc.get(key) not in value["$in"]:
                    return False
            else:
                if doc.get(key) != value:
                    return False
        else:
            if doc.get(key) != value:
                return False
    return True

client = None
db = MemoryDatabase()

logging.basicConfig(level=logging.DEBUG, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("sentinel")

app = FastAPI(title="SentinelAI", version="1.0.0")
api = APIRouter(prefix="/api")

# ---------------- Auth helpers ----------------
def hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=10)).decode()

def verify_pw(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False

def issue_token(uid: str, email: str, role: str) -> str:
    payload = {
        "sub": uid, "email": email, "role": role,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXP_HOURS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)

async def current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        log.warning("Missing or malformed Authorization header: %s", authorization)
        raise HTTPException(401, "Missing token")
    token = authorization.split(" ", 1)[1]
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
    except jwt.PyJWTError as exc:
        log.warning("Invalid JWT token: %s", exc)
        raise HTTPException(401, "Invalid token")
    log.debug("Decoded JWT claims: %s", decoded)
    user = await db.users.find_one({"id": decoded.get("sub")}, {"_id": 0, "password": 0})
    if not user:
        log.warning("Token validated but user lookup failed for sub=%s", decoded.get("sub"))
        raise HTTPException(401, "User not found")
    return user

async def user_from_token_str(token: str) -> Optional[Dict[str, Any]]:
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
    except jwt.PyJWTError:
        return None
    return await db.users.find_one({"id": decoded.get("sub")}, {"_id": 0, "password": 0})

# ---------------- Models ----------------
class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)
    name: str
    company: Optional[str] = "SentinelAI"
    role: Optional[str] = "engineer"

class LoginIn(BaseModel):
    email: EmailStr
    password: str

class IncidentIn(BaseModel):
    title: str
    description: str
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    service: str = "unknown"
    department: str = "Engineering"
    assignee: Optional[str] = None
    tags: List[str] = []

class IncidentUpdate(BaseModel):
    status: Optional[Literal["open", "investigating", "mitigated", "resolved"]] = None
    severity: Optional[Literal["critical", "high", "medium", "low"]] = None
    assignee: Optional[str] = None
    resolution: Optional[str] = None

class KBArticleIn(BaseModel):
    title: str
    category: str
    content: str
    tags: List[str] = []
    pinned: bool = False

class ChatIn(BaseModel):
    session_id: str
    message: str
    context: Optional[str] = None  # e.g., "incident:<id>", "kb", "doc:<id>"

class NotificationIn(BaseModel):
    title: str
    body: str
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    category: str = "system"

# ---------------- Util ----------------
def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()

def new_id() -> str:
    return str(uuid.uuid4())

def clean(doc):
    if not doc:
        return doc
    doc.pop("_id", None)
    doc.pop("password", None)
    return doc

# ---------------- Auth routes ----------------
@api.post("/auth/register")
async def register(body: RegisterIn):
    existing = await db.users.find_one({"email": body.email.lower()})
    if existing:
        raise HTTPException(409, "Email already registered")
    user = {
        "id": new_id(),
        "email": body.email.lower(),
        "name": body.name,
        "company": body.company or "SentinelAI",
        "role": body.role or "engineer",
        "password": hash_pw(body.password),
        "avatar": f"https://api.dicebear.com/9.x/glass/svg?seed={body.email}",
        "created_at": utcnow(),
    }
    await db.users.insert_one(user)
    token = issue_token(user["id"], user["email"], user["role"])
    return {"token": token, "user": clean({**user})}

@api.post("/auth/login")
async def login(body: LoginIn):
    user = await db.users.find_one({"email": body.email.lower()})
    if not user or not verify_pw(body.password, user["password"]):
        raise HTTPException(401, "Invalid credentials")
    token = issue_token(user["id"], user["email"], user["role"])
    return {"token": token, "user": clean({**user})}

@api.get("/auth/me")
async def me(user=Depends(current_user)):
    return user

# ---------------- Incidents ----------------
@api.get("/incidents")
async def list_incidents(q: Optional[str] = None, severity: Optional[str] = None,
                         status: Optional[str] = None, user=Depends(current_user)):
    query: Dict[str, Any] = {}
    if severity: query["severity"] = severity
    if status: query["status"] = status
    if q:
        query["$or"] = [{"title": {"$regex": q, "$options": "i"}}, {"description": {"$regex": q, "$options": "i"}}]
    docs = await db.incidents.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return docs

@api.post("/incidents")
async def create_incident(body: IncidentIn, user=Depends(current_user)):
    inc = {
        "id": new_id(),
        **body.model_dump(),
        "status": "open",
        "ai_confidence": round(random.uniform(0.72, 0.96), 2),
        "risk_score": random.randint(40, 95),
        "reporter": user["name"],
        "reporter_id": user["id"],
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "timeline": [{"ts": utcnow(), "event": "Incident created", "actor": user["name"]}],
        "rca": None,
        "resolution": None,
    }
    await db.incidents.insert_one(inc)
    await record_activity(user["name"], "created", inc["title"], "incident")
    return clean(inc)

@api.get("/incidents/{iid}")
async def get_incident(iid: str, user=Depends(current_user)):
    doc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "Not found")
    return doc

@api.patch("/incidents/{iid}")
async def update_incident(iid: str, body: IncidentUpdate, user=Depends(current_user)):
    doc = await db.incidents.find_one({"id": iid})
    if not doc:
        raise HTTPException(404, "Not found")
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    patch["updated_at"] = utcnow()
    timeline = doc.get("timeline", [])
    if "status" in patch:
        timeline.append({"ts": utcnow(), "event": f"Status changed to {patch['status']}", "actor": user["name"]})
    patch["timeline"] = timeline
    await db.incidents.update_one({"id": iid}, {"$set": patch})
    doc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if "status" in patch:
        await record_activity(user["name"], f"set status {patch['status']} on", doc["title"], "incident")
    return doc

@api.get("/incidents/{iid}/similar")
async def similar_incidents(iid: str, user=Depends(current_user)):
    """Historical Resolution Engine: find similar resolved incidents."""
    target = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not target:
        raise HTTPException(404, "Not found")
    # Naive similarity using service/severity/tags
    pool = await db.incidents.find(
        {"id": {"$ne": iid}, "status": "resolved"},
        {"_id": 0}
    ).to_list(200)
    scored = []
    for p in pool:
        score = 0
        if p.get("service") == target.get("service"): score += 35
        if p.get("severity") == target.get("severity"): score += 20
        if p.get("department") == target.get("department"): score += 10
        overlap = len(set(p.get("tags", [])) & set(target.get("tags", [])))
        score += min(35, overlap * 12)
        score += random.randint(0, 8)
        if score >= 30:
            scored.append({**p, "match_score": min(99, score)})
    scored.sort(key=lambda x: x["match_score"], reverse=True)
    return scored[:6]

# ---------------- RCA via LLM ----------------
import google.generativeai as genai

async def llm_chat(system: str, prompt: str, session_id: str = "default") -> str:
    try:
        api_key = os.environ.get("GEMINI_API_KEY")

        if not api_key:
            return "Gemini API key not configured."

        genai.configure(api_key=api_key)

        model = genai.GenerativeModel("gemini-2.5-flash")

        response = model.generate_content(
            f"{system}\n\n{prompt}"
        )

        if response and response.text:
            return response.text

        return "No response generated."

    except Exception as e:
        log.exception("Gemini Error")
        return f"(Gemini Error) {e}"
    
@api.post("/incidents/{iid}/rca")
async def generate_rca(iid: str, user=Depends(current_user)):
    inc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not inc:
        raise HTTPException(404, "Not found")
    prompt = (
        f"You are an SRE incident analyst. Provide a concise Root Cause Analysis for the incident below.\n"
        f"Return clear sections: Root Cause, Contributing Factors, Suggested Resolution (numbered steps), Preventive Actions.\n\n"
        f"Title: {inc['title']}\nDescription: {inc['description']}\nService: {inc.get('service')}\nSeverity: {inc.get('severity')}\nTags: {', '.join(inc.get('tags', []))}\n"
    )
    text = await llm_chat("You are SentinelAI, a precise enterprise SRE assistant.", prompt, session_id=f"rca-{iid}")
    await db.incidents.update_one({"id": iid}, {"$set": {"rca": text, "updated_at": utcnow()}})
    await record_activity("SentinelAI", "generated RCA for", inc["title"], "ai")
    return {"rca": text}

@api.post("/incidents/{iid}/rca-structured")
async def generate_rca_structured(iid: str, user=Depends(current_user)):
    """Structured RCA — returns JSON with problem_summary, possible_causes, evidence, suggested_resolution, executive_summary."""
    inc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not inc:
        raise HTTPException(404, "Not found")
    schema = (
        "{"
        "\"problem_summary\": \"<one-paragraph summary>\", "
        "\"affected_services\": [\"...\"], "
        "\"timeline_summary\": \"<short bullets joined by ;>\", "
        "\"possible_causes\": [{\"cause\":\"...\",\"likelihood\":\"high|medium|low\",\"evidence\":\"...\"}], "
        "\"suggested_resolution\": [\"step 1\", \"step 2\", \"...\"], "
        "\"preventive_actions\": [\"...\"], "
        "\"confidence\": 0.0_to_1.0, "
        "\"estimated_time_to_resolve_min\": <int>, "
        "\"executive_summary\": \"<2-3 sentences for execs>\""
        "}"
    )
    prompt = (
        "Produce a STRICT JSON object (no markdown, no commentary) matching this schema EXACTLY:\n" + schema +
        f"\n\nIncident:\nTitle: {inc['title']}\nDescription: {inc['description']}\nService: {inc.get('service')}\n"
        f"Severity: {inc.get('severity')}\nDepartment: {inc.get('department')}\nTags: {', '.join(inc.get('tags', []))}\n"
        f"Timeline: {json.dumps(inc.get('timeline', []), default=str)[:1500]}\n\n"
        "Be concrete and operational. Return JSON only."
    )
    raw = await llm_chat("You are SentinelAI. Always return strict JSON only.", prompt, session_id=f"rca-struct-{iid}")
    parsed = _safe_parse_json(raw, fallback={
        "problem_summary": inc.get("description", "")[:240],
        "affected_services": [inc.get("service", "unknown")],
        "timeline_summary": "; ".join([t.get("event", "") for t in inc.get("timeline", [])]),
        "possible_causes": [{"cause": "Indeterminate without telemetry", "likelihood": "medium", "evidence": "Limited signals available."}],
        "suggested_resolution": ["Acknowledge incident", "Engage on-call SME", "Roll back recent deploy", "Monitor for 30 minutes"],
        "preventive_actions": ["Add runbook", "Increase alert threshold sensitivity"],
        "confidence": 0.72,
        "estimated_time_to_resolve_min": 45,
        "executive_summary": f"Incident '{inc.get('title','')}' is under investigation; mitigation in progress.",
    })
    await db.incidents.update_one({"id": iid}, {"$set": {"rca_structured": parsed, "updated_at": utcnow()}})
    await record_activity("SentinelAI", "generated structured RCA for", inc["title"], "ai")
    return parsed

@api.post("/incidents/{iid}/executive-report")
async def executive_report(iid: str, user=Depends(current_user)):
    """Plain-text executive report suitable for leadership."""
    inc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not inc:
        raise HTTPException(404, "Not found")
    prompt = f"""
You are a Principal Site Reliability Engineer.

Write a professional executive incident report.

DO NOT use placeholders like:
[Date]
[X]
[Timestamp]
[Duration]

Use the incident information below.

Incident Title:
{inc["title"]}

Description:
{inc["description"]}

Severity:
{inc["severity"]}

Service:
{inc["service"]}

Status:
{inc["status"]}

Timeline:
{json.dumps(inc.get("timeline", []), indent=2)}

Generate:

1 Executive Summary

2 Customer Impact

3 Technical Root Cause

4 Resolution

5 Business Impact

6 Lessons Learned

7 Next Steps

If revenue loss is unknown, estimate a reasonable business impact instead of writing "$[X]".

Never output placeholders.
"""

    text = await llm_chat("You are SentinelAI, writing crisp executive summaries.", prompt, session_id=f"exec-{iid}")
    return {"report": text}

def _safe_parse_json(s: str, fallback: Dict[str, Any]) -> Dict[str, Any]:
    if not s:
        return fallback
    try:
        return json.loads(s)
    except Exception:
        # Try to extract first {...} block
        try:
            start = s.find("{"); end = s.rfind("}")
            if start != -1 and end > start:
                return json.loads(s[start:end+1])
        except Exception:
            pass
    return fallback

# ---------------- Enterprise Memory Engine ----------------
@api.get("/incidents/{iid}/memory")
async def enterprise_memory(iid: str, user=Depends(current_user)):
    """Single aggregated endpoint — flagship feature.
    Returns similar past incidents, related KB articles, related documents,
    a recommended resolution + confidence + estimated time."""
    inc = await db.incidents.find_one({"id": iid}, {"_id": 0})
    if not inc:
        raise HTTPException(404, "Not found")

    # ---- Similar incidents (richer scoring + extra fields) ----
    pool = await db.incidents.find({"id": {"$ne": iid}}, {"_id": 0}).to_list(400)
    target_tags = set(inc.get("tags", []))
    scored = []
    for p in pool:
        score = 0
        if p.get("service") == inc.get("service"): score += 35
        if p.get("severity") == inc.get("severity"): score += 18
        if p.get("department") == inc.get("department"): score += 10
        overlap = len(set(p.get("tags", [])) & target_tags)
        score += min(35, overlap * 12)
        # Title token similarity
        tt = set(inc.get("title", "").lower().split())
        pt = set(p.get("title", "").lower().split())
        score += min(10, len(tt & pt))
        if score >= 30:
            scored.append({**p, "match_score": min(99, score)})
    scored.sort(key=lambda x: x["match_score"], reverse=True)
    similar = scored[:6]

    # Synthesize TTR (estimated time to resolve, min) from resolved similar incidents
    resolved_similar = [s for s in similar if s.get("status") == "resolved"]
    eta_min = 0
    if resolved_similar:
        # synthetic but deterministic: average of "approx" durations from match_score
        eta_min = int(sum(max(15, 90 - (s["match_score"] // 2)) for s in resolved_similar) / len(resolved_similar))
    else:
        eta_min = {"critical": 60, "high": 45, "medium": 30, "low": 20}.get(inc.get("severity", "medium"), 30)

    # Success rate
    success_rate = round(100 * (len(resolved_similar) / max(1, len(similar))))

    # Recommended resolution — pick highest-confidence resolved
    rec = None
    for s in similar:
        if s.get("status") == "resolved" and s.get("resolution"):
            rec = {
                "from_incident_id": s["id"],
                "from_incident_title": s["title"],
                "engineer": s.get("assignee", "Unknown"),
                "resolution": s["resolution"],
                "match_score": s["match_score"],
                "confidence": min(0.97, 0.55 + s["match_score"] / 220),
            }
            break

    # ---- Related KB articles (regex on title + tags + service words) ----
    kb_query_terms = list(target_tags) + [inc.get("service", ""), inc.get("title", "").split()[0] if inc.get("title") else ""]
    kb_or = []
    for t in [t for t in kb_query_terms if t]:
        kb_or.append({"title": {"$regex": t, "$options": "i"}})
        kb_or.append({"content": {"$regex": t, "$options": "i"}})
        kb_or.append({"tags": t.lower()})
    kb_articles: List[Dict[str, Any]] = []
    if kb_or:
        kb_articles = await db.kb.find({"$or": kb_or}, {"_id": 0}).limit(5).to_list(5)
    if not kb_articles:
        kb_articles = await db.kb.find({"pinned": True}, {"_id": 0}).limit(3).to_list(3)

    # ---- Related documents (excerpt regex by title/tags/service) ----
    doc_or = []
    for t in [t for t in (list(target_tags) + [inc.get("service", "")]) if t]:
        doc_or.append({"excerpt": {"$regex": t, "$options": "i"}})
        doc_or.append({"name": {"$regex": t, "$options": "i"}})
    related_docs: List[Dict[str, Any]] = []
    if doc_or:
        related_docs = await db.documents.find({"$or": doc_or}, {"_id": 0, "excerpt": 0}).limit(5).to_list(5)

    # ---- Confidence: weighted blend ----
    confidence = round(min(0.97, 0.55 + (len(similar) * 0.04) + (len(kb_articles) * 0.02) + (0.05 if rec else 0)), 2)

    # ---- Engineers who fixed similar incidents ----
    engineers = []
    seen = set()
    for s in similar:
        n = s.get("assignee")
        if n and n not in seen and s.get("status") == "resolved":
            seen.add(n)
            engineers.append({"name": n, "incidents_resolved": len([x for x in similar if x.get("assignee") == n and x.get("status") == "resolved"])})
        if len(engineers) >= 4:
            break

    return {
        "similar_incidents": [{
            "id": s["id"], "title": s["title"], "severity": s["severity"], "status": s["status"],
            "service": s.get("service"), "assignee": s.get("assignee"), "resolution": s.get("resolution"),
            "match_score": s["match_score"], "created_at": s.get("created_at"),
        } for s in similar],
        "kb_articles": [{"id": a["id"], "title": a["title"], "category": a["category"]} for a in kb_articles],
        "documents": [{"id": d["id"], "name": d.get("name"), "owner": d.get("owner")} for d in related_docs],
        "engineers": engineers,
        "recommended_resolution": rec,
        "confidence": confidence,
        "estimated_time_to_resolve_min": eta_min,
        "success_rate_pct": success_rate,
        "computed_at": utcnow(),
    }

# ---------------- Heatmap ----------------
@api.get("/analytics/heatmap")
async def heatmap(user=Depends(current_user)):
    """7x24 heatmap (day-of-week × hour) of incident volume — derived from incidents.created_at + synthetic fill for empty cells."""
    docs = await db.incidents.find({}, {"_id": 0, "created_at": 1, "severity": 1}).to_list(500)
    grid = [[0]*24 for _ in range(7)]
    for d in docs:
        try:
            dt = datetime.fromisoformat(d["created_at"].replace("Z","+00:00")) if isinstance(d["created_at"], str) else d["created_at"]
            grid[dt.weekday()][dt.hour] += 1
        except Exception:
            continue
    # Pad with deterministic synthetic volume so the demo grid feels alive
    for r in range(7):
        for c in range(24):
            base = (r + c) % 5
            workday_boost = 2 if (1 <= r <= 4 and 9 <= c <= 18) else 0
            grid[r][c] += base + workday_boost
    return {
        "days": ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"],
        "hours": list(range(24)),
        "grid": grid,
    }

# ---------------- Document insights ----------------
@api.post("/documents/{did}/insights")
async def document_insights(did: str, user=Depends(current_user)):
    """Extract keywords + entities + related incidents from an uploaded document."""
    doc = await db.documents.find_one({"id": did}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "Not found")
    excerpt = (doc.get("excerpt") or "")[:3000]
    prompt = (
        "Return STRICT JSON (no markdown) with this shape:\n"
        "{\"keywords\":[\"...\"],\"entities\":[{\"text\":\"...\",\"type\":\"PERSON|ORG|SERVICE|TECH|DATE|LOCATION\"}],\"auto_tags\":[\"...\"],\"sentiment\":\"positive|neutral|negative\",\"confidence\":0.0_to_1.0}\n\n"
        f"Document: {doc.get('name')}\nContent excerpt:\n{excerpt}\n\nReturn JSON only."
    )
    raw = await llm_chat("You are SentinelAI Document Intelligence. Always return strict JSON.", prompt, session_id=f"insights-{did}")
    parsed = _safe_parse_json(raw, fallback={
        "keywords": [w for w in (doc.get("name","").replace(".pdf","").replace(".docx","").replace("_"," ").split()) if len(w) > 3][:8],
        "entities": [],
        "auto_tags": ["unclassified"],
        "sentiment": "neutral",
        "confidence": 0.65,
    })
    # Related incidents: text-search excerpt + keywords against incidents
    terms = list(set((parsed.get("keywords") or [])[:5]))
    rel_inc = []
    if terms:
        rel_inc = await db.incidents.find(
            {"$or": [{"title": {"$regex": t, "$options": "i"}} for t in terms if t]},
            {"_id": 0, "id": 1, "title": 1, "severity": 1, "status": 1}
        ).limit(5).to_list(5)
    parsed["related_incidents"] = rel_inc
    await db.documents.update_one({"id": did}, {"$set": {"insights": parsed}})
    return parsed

# ---------------- Copilot suggested actions ----------------
@api.post("/copilot/suggest-actions")
async def suggest_actions(payload: Dict[str, str], user=Depends(current_user)):
    """Given a user's last query/topic, return 3-4 short next-action chips for the UI."""
    text = (payload or {}).get("text", "")
    prompt = (
        "Return STRICT JSON array of 3-4 short actionable next-step chip labels (max 6 words each).\n"
        "Schema: [{\"label\":\"...\",\"intent\":\"summarize|investigate|notify|automate|escalate\"}]\n\n"
        f"Topic: {text}\n"
    )
    raw = await llm_chat("You are SentinelAI. Always return strict JSON.", prompt, session_id=f"sa-{user['id']}")
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return {"actions": data[:4]}
    except Exception:
        pass
    # Fallback chips
    return {"actions": [
        {"label": "Summarize for execs", "intent": "summarize"},
        {"label": "Find similar incidents", "intent": "investigate"},
        {"label": "Page on-call engineer", "intent": "escalate"},
        {"label": "Generate action plan", "intent": "automate"},
    ]}

# ---------------- Chat / Copilot ----------------
@api.post("/copilot/chat")
async def copilot_chat(body: ChatIn, user=Depends(current_user)):
    """Persist message + return assistant reply (non-streaming for simplicity, animated typewriter on UI)."""
    history = await db.chats.find({"session_id": body.session_id, "user_id": user["id"]}, {"_id": 0}).sort("ts", 1).to_list(50)
    # Persist user msg
    user_msg = {"id": new_id(), "session_id": body.session_id, "user_id": user["id"], "role": "user", "content": body.message, "ts": utcnow()}
    await db.chats.insert_one(user_msg)

    system = (
        "You are SentinelAI Copilot — an enterprise operations AI assistant for SRE, security, knowledge & documents. "
        "Be concise, structured, and action-oriented. Use markdown with headings, bullet lists, and code fences when helpful."
    )
    # Build single prompt with last few turns
    convo = "\n".join([f"{m['role']}: {m['content']}" for m in history[-8:]])
    prompt = f"Conversation so far:\n{convo}\n\nuser: {body.message}\n\nReply as SentinelAI."
    reply = await llm_chat(system, prompt, session_id=body.session_id)
    asst = {"id": new_id(), "session_id": body.session_id, "user_id": user["id"], "role": "assistant", "content": reply, "ts": utcnow()}
    await db.chats.insert_one(asst)
    return {"reply": reply, "message_id": asst["id"]}

@api.post("/copilot/chat/stream")
async def copilot_chat_stream(body: ChatIn, user=Depends(current_user)):
    """Server-Sent Events streaming endpoint. Streams tokens as they arrive from the LLM."""
    history = await db.chats.find({"session_id": body.session_id, "user_id": user["id"]}, {"_id": 0}).sort("ts", 1).to_list(50)
    user_msg = {"id": new_id(), "session_id": body.session_id, "user_id": user["id"], "role": "user", "content": body.message, "ts": utcnow()}
    await db.chats.insert_one(user_msg)

    system = (
        "You are SentinelAI Copilot — an enterprise operations AI assistant for SRE, security, knowledge & documents. "
        "Be concise, structured, and action-oriented. Use markdown with headings, bullet lists, and code fences when helpful."
    )
    convo = "\n".join([f"{m['role']}: {m['content']}" for m in history[-8:]])
    prompt = f"Conversation so far:\n{convo}\n\nuser: {body.message}\n\nReply as SentinelAI."
    asst_id = new_id()

    async def event_gen():
        full = ""
        # Send opening event with the assistant message id
        yield f"event: start\ndata: {json.dumps({'id': asst_id})}\n\n"
        try:
            genai.configure(api_key=os.environ.get("GEMINI_API_KEY"))

            model = genai.GenerativeModel("gemini-2.5-flash")

            response = model.generate_content(
                f"{system}\n\n{prompt}",
                stream=True,
            )

            for chunk in response:
                if hasattr(chunk, "text") and chunk.text:
                    full += chunk.text
                    yield f"event: delta\ndata: {json.dumps({'t': chunk.text})}\n\n"
        except Exception as e:
            log.exception("stream_message failure")
            fallback = f"(AI temporarily unavailable: {e}) Please retry shortly."
            for ch in fallback:
                full += ch
                yield f"event: delta\ndata: {json.dumps({'t': ch})}\n\n"
                await asyncio.sleep(0.005)
        # Persist final
        await db.chats.insert_one({"id": asst_id, "session_id": body.session_id, "user_id": user["id"], "role": "assistant", "content": full, "ts": utcnow()})
        yield f"event: done\ndata: {json.dumps({'id': asst_id})}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )

@api.get("/copilot/sessions")
async def copilot_sessions(user=Depends(current_user)):
    chats = await db.chats.find(
        {"user_id": user["id"]},
        {"_id": 0}
    ).sort("ts", 1).to_list(1000)

    sessions = {}

    for chat in chats:
        sid = chat.get("session_id")
        if not sid:
            continue

        if sid not in sessions:
            sessions[sid] = {
                "session_id": sid,
                "title": chat.get("content", "New Chat")[:60],
                "last_ts": chat.get("ts"),
                "count": 0,
            }

        sessions[sid]["count"] += 1
        sessions[sid]["last_ts"] = chat.get("ts")

    result = sorted(
        sessions.values(),
        key=lambda x: x["last_ts"] or "",
        reverse=True,
    )

    return result

@api.get("/copilot/sessions/{sid}")
async def copilot_session_messages(sid: str, user=Depends(current_user)):
    msgs = await db.chats.find({"session_id": sid, "user_id": user["id"]}, {"_id": 0}).sort("ts", 1).to_list(500)
    return msgs

@api.delete("/copilot/sessions/{sid}")
async def delete_session(sid: str, user=Depends(current_user)):
    await db.chats.delete_many({"session_id": sid, "user_id": user["id"]})
    return {"ok": True}

# ---------------- Knowledge Base ----------------
@api.get("/kb")
async def list_kb(q: Optional[str] = None, category: Optional[str] = None, user=Depends(current_user)):
    query: Dict[str, Any] = {}
    if category: query["category"] = category
    if q:
        query["$or"] = [{"title": {"$regex": q, "$options": "i"}}, {"content": {"$regex": q, "$options": "i"}}, {"tags": {"$in": [q.lower()]}}]
    docs = await db.kb.find(query, {"_id": 0}).sort("updated_at", -1).to_list(500)
    return docs

@api.post("/kb")
async def create_kb(body: KBArticleIn, user=Depends(current_user)):
    art = {"id": new_id(), **body.model_dump(), "author": user["name"], "created_at": utcnow(), "updated_at": utcnow(), "views": 0}
    await db.kb.insert_one(art)
    return clean(art)

@api.get("/kb/{aid}")
async def get_kb(aid: str, user=Depends(current_user)):
    doc = await db.kb.find_one({"id": aid}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "Not found")
    await db.kb.update_one({"id": aid}, {"$inc": {"views": 1}})
    return doc

@api.post("/kb/ask")
async def kb_ask(payload: Dict[str, str], user=Depends(current_user)):
    question = payload.get("question", "")
    arts = await db.kb.find({}, {"_id": 0}).limit(20).to_list(20)
    ctx = "\n\n".join([f"[{a['title']}]\n{a['content'][:600]}" for a in arts])
    prompt = f"Knowledge Base context:\n{ctx}\n\nUser question: {question}\n\nProvide a concise answer with citations [Title]."
    ans = await llm_chat("You are SentinelAI KB Assistant. Answer using provided KB articles.", prompt, session_id=f"kb-{user['id']}")
    return {"answer": ans}

# ---------------- Documents ----------------
def extract_text(filename: str, mime: str, content: bytes) -> str:
    """Extract plain text from PDF/DOCX/XLSX/TXT/CSV/MD. Best-effort."""
    name = (filename or "").lower()
    m = (mime or "").lower()
    try:
        if name.endswith(".pdf") or "pdf" in m:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(content))
            return "\n\n".join((page.extract_text() or "") for page in reader.pages[:50])
        if name.endswith(".docx") or "officedocument.wordprocessingml" in m:
            import docx
            doc = docx.Document(io.BytesIO(content))
            return "\n".join(p.text for p in doc.paragraphs)
        if name.endswith(".xlsx") or "officedocument.spreadsheetml" in m:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            chunks = []
            for ws in wb.worksheets[:5]:
                chunks.append(f"# Sheet: {ws.title}")
                for row in ws.iter_rows(values_only=True, max_row=200):
                    chunks.append("\t".join("" if v is None else str(v) for v in row))
            return "\n".join(chunks)
    except Exception as e:
        log.warning("extract_text failed for %s: %s", filename, e)
    # Fallback: decode as text
    try:
        return content.decode("utf-8", errors="ignore")
    except Exception:
        return ""

@api.post("/documents/upload")
async def upload_doc(file: UploadFile = File(...), user=Depends(current_user)):
    content = await file.read()
    size = len(content)
    text = extract_text(file.filename, file.content_type or "", content)
    excerpt = text[:8000]
    doc = {
        "id": new_id(),
        "name": file.filename,
        "mime": file.content_type,
        "size": size,
        "excerpt": excerpt,
        "char_count": len(text),
        "tags": [],
        "owner": user["name"],
        "owner_id": user["id"],
        "uploaded_at": utcnow(),
    }
    await db.documents.insert_one(doc)
    await record_activity(user["name"], "uploaded", file.filename or "document", "doc")
    return clean(doc)

@api.get("/documents")
async def list_documents(user=Depends(current_user)):
    docs = await db.documents.find({}, {"_id": 0}).sort("uploaded_at", -1).to_list(200)
    return docs

@api.post("/documents/{did}/summarize")
async def summarize_doc(did: str, user=Depends(current_user)):
    doc = await db.documents.find_one({"id": did}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "Not found")
    excerpt = doc.get("excerpt") or doc.get("name", "")
    prompt = f"Summarize the following document content in 6 bullet points. Document: {doc['name']}\n\nContent:\n{excerpt[:3500]}"
    summary = await llm_chat("You are SentinelAI Document Intelligence.", prompt, session_id=f"doc-{did}")
    await db.documents.update_one({"id": did}, {"$set": {"summary": summary}})
    return {"summary": summary}

@api.post("/documents/{did}/ask")
async def ask_doc(did: str, payload: Dict[str, str], user=Depends(current_user)):
    doc = await db.documents.find_one({"id": did}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "Not found")
    q = payload.get("question", "")
    prompt = f"Document '{doc['name']}' content:\n{doc.get('excerpt','')[:3500]}\n\nQuestion: {q}\n\nAnswer concisely."
    ans = await llm_chat("You are SentinelAI Document Intelligence.", prompt, session_id=f"doc-{did}")
    return {"answer": ans}

# ---------------- Activity broadcaster + WebSocket ----------------
class ActivityHub:
    def __init__(self):
        self.clients: Set[WebSocket] = set()
        self.lock = asyncio.Lock()

    async def connect(self, ws: WebSocket):
        async with self.lock:
            self.clients.add(ws)

    async def disconnect(self, ws: WebSocket):
        async with self.lock:
            self.clients.discard(ws)

    async def broadcast(self, payload: Dict[str, Any]):
        msg = json.dumps(payload, default=str)
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        if dead:
            async with self.lock:
                for ws in dead:
                    self.clients.discard(ws)

hub = ActivityHub()

async def record_activity(actor: str, action: str, target: str, kind: str = "system"):
    item = {"id": new_id(), "ts": utcnow(), "actor": actor, "action": action, "target": target, "kind": kind}
    try:
        await db.activity.insert_one(dict(item))
    except Exception:
        pass
    await hub.broadcast({"type": "activity", "item": item})

@app.websocket("/api/ws/activity")
async def ws_activity(ws: WebSocket, token: str = Query(...)):
    user = await user_from_token_str(token)
    if not user:
        await ws.close(code=4401)
        return
    await ws.accept()
    await hub.connect(ws)
    try:
        # send a hello
        await ws.send_text(json.dumps({"type": "hello", "ts": utcnow()}))
        while True:
            # keepalive: client may send pings; we just echo
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_text(json.dumps({"type": "pong", "ts": utcnow()}))
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.disconnect(ws)

@api.post("/activity/simulate")
async def simulate_activity(user=Depends(current_user)):
    """Generate a synthetic activity event — useful to demo the live feed."""
    samples = [
        ("acknowledged", "Latency spike on payments-api p99", "incident"),
        ("generated RCA for", "OAuth token refresh failures", "ai"),
        ("published", "Runbook: Kafka backpressure tuning", "kb"),
        ("uploaded", "Q4 Architecture Review.pdf", "doc"),
        ("resolved", "CDN cache miss anomaly", "incident"),
    ]
    a, t, k = random.choice(samples)
    await record_activity(user["name"], a, t, k)
    return {"ok": True}

# ---------------- Connectors ----------------
CONNECTOR_CATALOG = [
    {"slug": "pagerduty", "name": "PagerDuty", "category": "Alerting", "description": "Sync on-call rotations and acknowledge incidents directly from SentinelAI.", "color": "#06AC38"},
    {"slug": "slack", "name": "Slack", "category": "Messaging", "description": "Post incident updates, AI summaries, and war-room notifications.", "color": "#4A154B"},
    {"slug": "jira", "name": "Jira", "category": "Ticketing", "description": "Create and update tickets from incidents and AI suggestions.", "color": "#0052CC"},
    {"slug": "github", "name": "GitHub", "category": "Source", "description": "Link incidents to commits, PRs, and deployment events.", "color": "#181717"},
    {"slug": "datadog", "name": "Datadog", "category": "Observability", "description": "Ingest alerts, traces, and synthetic check failures.", "color": "#632CA6"},
    {"slug": "servicenow", "name": "ServiceNow", "category": "ITSM", "description": "Bi-directional incident sync with ServiceNow ITSM workflows.", "color": "#293E40"},
]

@api.get("/connectors")
async def list_connectors(user=Depends(current_user)):
    installed = {c["slug"]: c async for c in db.connectors.find({"workspace": "default"}, {"_id": 0})}
    out = []
    for cat in CONNECTOR_CATALOG:
        inst = installed.get(cat["slug"])
        out.append({**cat, "status": inst.get("status", "disconnected") if inst else "disconnected",
                    "connected_at": inst.get("connected_at") if inst else None,
                    "config": inst.get("config", {}) if inst else {}})
    return out

@api.post("/connectors/{slug}/connect")
async def connect_connector(slug: str, payload: Dict[str, Any], user=Depends(current_user)):
    cat = next((c for c in CONNECTOR_CATALOG if c["slug"] == slug), None)
    if not cat:
        raise HTTPException(404, "Connector not found")
    # Store config (we don't actually call out — demo). Mask secrets.
    cfg = {k: (("***" + str(v)[-4:]) if "secret" in k.lower() or "token" in k.lower() or "key" in k.lower() else v) for k, v in (payload or {}).items()}
    await db.connectors.update_one(
        {"workspace": "default", "slug": slug},
        {"$set": {"workspace": "default", "slug": slug, "status": "connected", "config": cfg, "connected_at": utcnow()}},
        upsert=True,
    )
    await record_activity(user["name"], f"connected {cat['name']}", "integrations", "connector")
    return {"ok": True}

@api.post("/connectors/{slug}/disconnect")
async def disconnect_connector(slug: str, user=Depends(current_user)):
    await db.connectors.update_one({"workspace": "default", "slug": slug}, {"$set": {"status": "disconnected"}})
    return {"ok": True}

@api.post("/connectors/{slug}/test")
async def test_connector(slug: str, user=Depends(current_user)):
    rec = await db.connectors.find_one({"workspace": "default", "slug": slug})
    if not rec or rec.get("status") != "connected":
        raise HTTPException(400, "Connector not connected")
    await asyncio.sleep(0.4)
    return {"ok": True, "latency_ms": random.randint(40, 220), "checked_at": utcnow()}

# ---------------- Notifications ----------------
@api.get("/notifications")
async def list_notifications(user=Depends(current_user)):
    docs = await db.notifications.find({"user_id": {"$in": [user["id"], "ALL"]}}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return docs

@api.post("/notifications/{nid}/read")
async def mark_read(nid: str, user=Depends(current_user)):
    await db.notifications.update_one({"id": nid}, {"$set": {"read": True}})
    return {"ok": True}

@api.post("/notifications/read-all")
async def mark_all_read(user=Depends(current_user)):
    await db.notifications.update_many({"user_id": {"$in": [user["id"], "ALL"]}}, {"$set": {"read": True}})
    return {"ok": True}

# ---------------- Organization ----------------
@api.get("/org/departments")
async def departments(user=Depends(current_user)):
    return await db.departments.find({}, {"_id": 0}).to_list(200)

@api.get("/org/employees")
async def employees(user=Depends(current_user)):
    return await db.employees.find({}, {"_id": 0}).to_list(500)

# ---------------- Analytics ----------------
@api.get("/analytics/overview")
async def analytics_overview(user=Depends(current_user)):
    total = await db.incidents.count_documents({})
    open_c = await db.incidents.count_documents({"status": "open"})
    resolved = await db.incidents.count_documents({"status": "resolved"})
    critical = await db.incidents.count_documents({"severity": "critical"})
    # Trends 14 days (synthetic but seeded-consistent)
    trends = []
    base = 18
    for i in range(14):
        d = (datetime.now(timezone.utc) - timedelta(days=13 - i)).strftime("%b %d")
        trends.append({"date": d, "incidents": base + ((i * 7) % 11), "resolved": base + ((i * 5) % 9) - 1, "ai_assists": 12 + ((i * 3) % 14)})
    severity_dist = [
        {"name": "Critical", "value": critical or 6},
        {"name": "High", "value": await db.incidents.count_documents({"severity": "high"}) or 11},
        {"name": "Medium", "value": await db.incidents.count_documents({"severity": "medium"}) or 14},
        {"name": "Low", "value": await db.incidents.count_documents({"severity": "low"}) or 7},
    ]
    departments_perf = [
        {"name": "Engineering", "mttr": 38, "resolved": 42, "open": 6},
        {"name": "Security", "mttr": 22, "resolved": 28, "open": 3},
        {"name": "DevOps", "mttr": 31, "resolved": 35, "open": 4},
        {"name": "Data", "mttr": 47, "resolved": 18, "open": 5},
        {"name": "Support", "mttr": 19, "resolved": 51, "open": 2},
    ]
    ai_usage = [{"name": d, "queries": 80 + ((i * 11) % 55)} for i, d in enumerate(["Mon","Tue","Wed","Thu","Fri","Sat","Sun"])]
    return {
        "kpi": {
            "incident_health": 92,
            "system_health": 96,
            "ai_confidence": 88,
            "risk_score": 27,
            "avg_response_min": 14,
            "open_incidents": open_c,
            "resolved_incidents": resolved,
            "total_incidents": total,
        },
        "trends": trends,
        "severity_dist": severity_dist,
        "departments_perf": departments_perf,
        "ai_usage": ai_usage,
    }

# ---------------- Activity feed ----------------
@api.get("/activity")
async def activity_feed(user=Depends(current_user)):
    docs = await db.activity.find({}, {"_id": 0}).sort("ts", -1).limit(20).to_list(20)
    return docs

# ---------------- Seeder ----------------
async def seed():
    # Idempotent admin
    admin = await db.users.find_one({"email": SEED_ADMIN_EMAIL.lower()})
    if not admin:
        admin = {
            "id": new_id(), "email": SEED_ADMIN_EMAIL.lower(), "name": "Aria Voss",
            "company": "SentinelAI", "role": "admin",
            "password": hash_pw(SEED_ADMIN_PASSWORD),
            "avatar": "https://api.dicebear.com/9.x/glass/svg?seed=aria",
            "created_at": utcnow(),
        }
        await db.users.insert_one(admin)
        log.info("Seeded admin user %s", SEED_ADMIN_EMAIL)

    if await db.incidents.count_documents({}) == 0:
        services = ["payments-api", "auth-service", "checkout-web", "data-pipeline", "search-index", "notification-bus"]
        depts = ["Engineering", "Security", "DevOps", "Data", "Support"]
        sevs = ["critical", "high", "medium", "low"]
        statuses_open = ["open", "investigating", "mitigated"]
        sample_titles = [
            ("Latency spike on payments-api p99", "p99 latency exceeded 1.2s for 7 minutes; downstream timeout cascades observed."),
            ("OAuth token refresh failures", "Spike in 401s from auth-service after recent JWKS rotation."),
            ("Checkout 5xx surge in EU region", "EU-WEST-1 returning 503s for 12% of carts during peak hours."),
            ("ETL job lag on revenue pipeline", "Daily revenue ETL is 90 minutes behind SLA; backpressure on Kafka topic."),
            ("Search index drift detected", "Product index missing 1.4% of catalog after partial reindex."),
            ("Email deliverability drop", "Transactional email open rate down 22%; possible SPF/DKIM regression."),
            ("Suspicious login pattern detected", "Multiple failed admin logins from 3 new ASNs in 4 minutes."),
            ("DB replica lag > 60s", "Read replica lag on analytics-db crossed alert threshold."),
            ("CDN cache miss anomaly", "Static asset miss rate jumped from 4% to 38% globally."),
            ("Memory leak in worker pool", "RSS climbing linearly on worker-pool-3; OOM in 8h projection."),
            ("Webhook delivery retries spiking", "External webhook 5xx retries up 4x — partner endpoint suspect."),
            ("TLS cert renewal pending", "Cert for api.sentinel.ai expires in 5 days; ACME renewal stuck."),
            ("Permissions drift on S3 bucket", "audit-logs bucket flagged for public-read ACL change."),
            ("Slack notifier outage", "On-call notifications failing for 6 minutes; backup pager firing."),
            ("Feature flag rollback", "experiment-x rolled back; 0.7% conversion regression."),
            ("Background job queue stalled", "Sidekiq queue depth at 18k and rising."),
            ("Region failover rehearsal", "Planned rehearsal completed with 3 follow-ups."),
            ("API gateway 502 burst", "Edge gateway returned 502s for 90 seconds across all regions."),
        ]
        now = datetime.now(timezone.utc)
        all_inc = []
        for i, (title, desc) in enumerate(sample_titles):
            sev = sevs[i % 4]
            status = "resolved" if i % 3 != 0 else statuses_open[i % 3]
            inc = {
                "id": new_id(),
                "title": title,
                "description": desc,
                "severity": sev,
                "service": services[i % len(services)],
                "department": depts[i % len(depts)],
                "assignee": ["Aria Voss", "Kenji Park", "Marisol Diaz", "Theo Klein", "Priya Nair"][i % 5],
                "tags": random.sample(["latency", "auth", "db", "kafka", "cdn", "tls", "memory", "security", "etl", "search"], k=3),
                "status": status,
                "ai_confidence": round(random.uniform(0.72, 0.96), 2),
                "risk_score": random.randint(40, 95),
                "reporter": "AlertManager",
                "reporter_id": "system",
                "created_at": (now - timedelta(hours=random.randint(2, 480))).isoformat(),
                "updated_at": now.isoformat(),
                "timeline": [
                    {"ts": (now - timedelta(hours=random.randint(2, 480))).isoformat(), "event": "Detected via AlertManager", "actor": "system"},
                    {"ts": (now - timedelta(hours=random.randint(1, 200))).isoformat(), "event": "Acknowledged by on-call", "actor": "Kenji Park"},
                ],
                "rca": None,
                "resolution": "Rolled back deploy, scaled service horizontally, added guardrail alert." if status == "resolved" else None,
            }
            all_inc.append(inc)
        await db.incidents.insert_many(all_inc)
        log.info("Seeded %d incidents", len(all_inc))

    if await db.kb.count_documents({}) == 0:
        articles = [
            ("Runbook: OAuth Token Refresh Failures", "SRE Runbooks",
             "## Symptoms\n- 401s spike from auth-service\n- JWKS mismatch errors\n\n## Diagnosis\n1. Check JWKS rotation logs\n2. Verify clock skew across pods\n3. Force JWKS cache invalidation\n\n## Resolution\n```bash\nkubectl rollout restart deploy/auth-service\n```\nMonitor 401 rate; should normalize within 4 minutes."),
            ("SOP: Production Deployment Window", "Operations", "Standard deploy windows: Tue/Thu 10:00–14:00 UTC. Freeze: Black Friday week, end-of-quarter."),
            ("Policy: Data Retention", "Compliance", "PII logs retained 90 days. Audit logs 7 years. Backups encrypted with KMS."),
            ("Architecture: Payments Pipeline", "Architecture", "payments-api → kafka(payments.events) → ledger-service → settlement-db. SLO p99 < 600ms."),
            ("HR Policy: Remote Work", "HR", "Hybrid policy: 3 days in-office. WFH allowance €120/mo for equipment."),
            ("Security: Incident Response Tier 1", "Security", "Triage in 5 minutes. Page on-call. Open war-room. File post-mortem within 72h."),
            ("Knowledge: Kafka Backpressure Tuning", "Engineering", "Tune `linger.ms`, `batch.size`, increase partitions, monitor consumer lag."),
            ("FAQ: Customer Refund Policy", "Customer Support", "Refunds within 30 days, full money back. After 30: prorated credit."),
        ]
        await db.kb.insert_many([
            {"id": new_id(), "title": t, "category": c, "content": cnt, "tags": [c.lower()], "pinned": i < 2, "views": random.randint(50, 1200),
             "author": "Aria Voss", "created_at": utcnow(), "updated_at": utcnow()}
            for i, (t, c, cnt) in enumerate(articles)
        ])
        log.info("Seeded KB")

    if await db.departments.count_documents({}) == 0:
        depts = [
            {"id": new_id(), "name": "Engineering", "head": "Aria Voss", "headcount": 64, "open_incidents": 6},
            {"id": new_id(), "name": "Security", "head": "Marisol Diaz", "headcount": 18, "open_incidents": 3},
            {"id": new_id(), "name": "DevOps", "head": "Kenji Park", "headcount": 22, "open_incidents": 4},
            {"id": new_id(), "name": "Data", "head": "Theo Klein", "headcount": 27, "open_incidents": 5},
            {"id": new_id(), "name": "Support", "head": "Priya Nair", "headcount": 35, "open_incidents": 2},
        ]
        await db.departments.insert_many(depts)
        employees = []
        names = ["Aria Voss","Kenji Park","Marisol Diaz","Theo Klein","Priya Nair","Liam Chen","Sofia Rojas","Yusuf Demir","Hana Saito","Ezra Cohen","Naomi Park","Idris Bello"]
        roles = ["Staff Engineer", "SRE Lead", "Security Analyst", "Data Engineer", "Support Manager", "Backend Engineer"]
        for i, n in enumerate(names):
            employees.append({"id": new_id(), "name": n, "role": roles[i % len(roles)], "department": depts[i % 5]["name"], "email": n.lower().replace(" ", ".") + "@sentinel.ai", "avatar": f"https://api.dicebear.com/9.x/glass/svg?seed={n}"})
        await db.employees.insert_many(employees)
        log.info("Seeded org")

    if await db.notifications.count_documents({}) == 0:
        notifs = [
            {"id": new_id(), "user_id": "ALL", "title": "Critical incident detected", "body": "Latency spike on payments-api p99", "priority": "critical", "category": "incident", "read": False, "created_at": utcnow()},
            {"id": new_id(), "user_id": "ALL", "title": "Knowledge base updated", "body": "New runbook: OAuth Token Refresh Failures", "priority": "low", "category": "knowledge", "read": False, "created_at": utcnow()},
            {"id": new_id(), "user_id": "ALL", "title": "AI Confidence improved", "body": "Model retrained with 480 new incidents", "priority": "medium", "category": "ai", "read": True, "created_at": utcnow()},
            {"id": new_id(), "user_id": "ALL", "title": "On-call rotation update", "body": "Kenji Park is on-call this week", "priority": "low", "category": "team", "read": False, "created_at": utcnow()},
        ]
        await db.notifications.insert_many(notifs)

    if await db.activity.count_documents({}) == 0:
        acts = [
            {"id": new_id(), "ts": utcnow(), "actor": "Aria Voss", "action": "resolved", "target": "Email deliverability drop", "kind": "incident"},
            {"id": new_id(), "ts": utcnow(), "actor": "Kenji Park", "action": "acknowledged", "target": "Latency spike on payments-api p99", "kind": "incident"},
            {"id": new_id(), "ts": utcnow(), "actor": "Marisol Diaz", "action": "published", "target": "SOP: Production Deployment Window", "kind": "kb"},
            {"id": new_id(), "ts": utcnow(), "actor": "SentinelAI", "action": "generated RCA for", "target": "OAuth token refresh failures", "kind": "ai"},
            {"id": new_id(), "ts": utcnow(), "actor": "Theo Klein", "action": "uploaded", "target": "Q4 Architecture Review.pdf", "kind": "doc"},
        ]
        await db.activity.insert_many(acts)

@api.get("/")
async def root():
    return {"app": "SentinelAI", "version": "1.0.0", "status": "ok"}

app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def on_startup():
    await seed()

@app.on_event("shutdown")
async def on_shutdown():
    if client is not None:
        client.close()