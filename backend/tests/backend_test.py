"""SentinelAI backend integration tests."""
import os
import io
import uuid
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    for candidate in [
        os.path.join(os.path.dirname(__file__), "..", "..", "frontend", ".env"),
        "/app/frontend/.env",
        os.path.join(os.getcwd(), "frontend", ".env"),
    ]:
        try:
            with open(candidate) as f:
                for line in f:
                    if line.startswith("REACT_APP_BACKEND_URL="):
                        BASE_URL = line.split("=", 1)[1].strip().rstrip("/")
                        break
                if BASE_URL:
                    break
        except Exception:
            continue
if not BASE_URL:
    BASE_URL = "http://127.0.0.1:8000"

ADMIN_EMAIL = "admin@sentinelai.io"
ADMIN_PASSWORD = "Sentinel@2026"

# ------------------------- fixtures -------------------------

@pytest.fixture(scope="session")
def session():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s

@pytest.fixture(scope="session")
def admin_token(session):
    r = session.post(f"{BASE_URL}/api/auth/login",
                     json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
    assert r.status_code == 200, f"Admin login failed: {r.status_code} {r.text}"
    return r.json()["token"]

@pytest.fixture(scope="session")
def auth_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}

# ------------------------- auth tests -------------------------

class TestAuth:
    def test_login_admin(self, session):
        r = session.post(f"{BASE_URL}/api/auth/login",
                         json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
        assert r.status_code == 200
        data = r.json()
        assert "token" in data and isinstance(data["token"], str)
        assert "user" in data and data["user"]["email"] == ADMIN_EMAIL

    def test_login_bad_password(self, session):
        r = session.post(f"{BASE_URL}/api/auth/login",
                         json={"email": ADMIN_EMAIL, "password": "wrongpassword"}, timeout=30)
        assert r.status_code == 401

    def test_register_new_user(self, session):
        email = f"test_{uuid.uuid4().hex[:10]}@sentinelai.io"
        r = session.post(f"{BASE_URL}/api/auth/register", json={
            "email": email, "password": "Password@123", "name": "Test User", "role": "engineer"
        }, timeout=30)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "token" in data
        assert data["user"]["email"] == email
        # Duplicate
        r2 = session.post(f"{BASE_URL}/api/auth/register", json={
            "email": email, "password": "Password@123", "name": "Test User", "role": "engineer"
        }, timeout=30)
        assert r2.status_code == 409

    def test_me_with_token(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/auth/me", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["email"] == ADMIN_EMAIL

    def test_me_without_token(self, session):
        r = session.get(f"{BASE_URL}/api/auth/me", timeout=30)
        assert r.status_code == 401

    def test_me_invalid_token(self, session):
        r = session.get(f"{BASE_URL}/api/auth/me",
                        headers={"Authorization": "Bearer not-a-token"}, timeout=30)
        assert r.status_code == 401


# ------------------------- incidents -------------------------

class TestIncidents:
    def test_list_seeded(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/incidents", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        data = r.json()
        assert isinstance(data, list) and len(data) >= 15, f"expected >=15, got {len(data)}"

    def test_filter_severity(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/incidents?severity=critical", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert all(i["severity"] == "critical" for i in items)

    def test_filter_status(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/incidents?status=resolved", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert all(i["status"] == "resolved" for i in items)

    def test_search_oauth(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/incidents?q=oauth", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert len(items) >= 1
        # at least one item references oauth
        blob = " ".join([(i.get("title", "") + " " + i.get("description", "")).lower() for i in items])
        assert "oauth" in blob

    def test_create_get_update(self, session, auth_headers):
        payload = {
            "title": "TEST_incident_" + uuid.uuid4().hex[:6],
            "description": "Auto-test incident",
            "severity": "high",
            "service": "auth",
            "department": "Engineering",
            "tags": ["test"],
        }
        r = session.post(f"{BASE_URL}/api/incidents", headers=auth_headers, json=payload, timeout=30)
        assert r.status_code == 200, r.text
        inc = r.json()
        iid = inc["id"]
        assert inc["title"] == payload["title"]
        assert isinstance(inc.get("timeline", []), list) and len(inc["timeline"]) >= 1

        r2 = session.get(f"{BASE_URL}/api/incidents/{iid}", headers=auth_headers, timeout=30)
        assert r2.status_code == 200
        assert r2.json()["id"] == iid

        r3 = session.patch(f"{BASE_URL}/api/incidents/{iid}", headers=auth_headers,
                           json={"status": "investigating"}, timeout=30)
        assert r3.status_code == 200
        updated = r3.json()
        assert updated["status"] == "investigating"
        assert len(updated["timeline"]) >= 2

    def test_similar(self, session, auth_headers):
        # pick a critical incident
        r = session.get(f"{BASE_URL}/api/incidents?severity=critical", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        if not items:
            items = session.get(f"{BASE_URL}/api/incidents", headers=auth_headers, timeout=30).json()
        iid = items[0]["id"]
        r2 = session.get(f"{BASE_URL}/api/incidents/{iid}/similar", headers=auth_headers, timeout=30)
        assert r2.status_code == 200
        sims = r2.json()
        assert isinstance(sims, list)
        if sims:
            for s in sims:
                assert "match_score" in s
                assert 0 <= s["match_score"] <= 99

    def test_rca(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/incidents", headers=auth_headers, timeout=30)
        iid = r.json()[0]["id"]
        r2 = session.post(f"{BASE_URL}/api/incidents/{iid}/rca", headers=auth_headers, timeout=120)
        assert r2.status_code == 200, r2.text
        data = r2.json()
        assert "rca" in data and isinstance(data["rca"], str) and len(data["rca"]) > 0


# ------------------------- copilot -------------------------

class TestCopilot:
    def test_chat_and_session(self, session, auth_headers):
        sid = "test-session-" + uuid.uuid4().hex[:8]
        r = session.post(f"{BASE_URL}/api/copilot/chat", headers=auth_headers,
                         json={"session_id": sid, "message": "Hello, what can you do?"}, timeout=120)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "reply" in data and isinstance(data["reply"], str) and len(data["reply"]) > 0
        assert "message_id" in data

        # List sessions
        rs = session.get(f"{BASE_URL}/api/copilot/sessions", headers=auth_headers, timeout=30)
        assert rs.status_code == 200
        sessions = rs.json()
        assert any(s.get("session_id") == sid or s.get("id") == sid for s in sessions)

        # Messages
        rm = session.get(f"{BASE_URL}/api/copilot/sessions/{sid}", headers=auth_headers, timeout=30)
        assert rm.status_code == 200
        msgs = rm.json()
        assert isinstance(msgs, list) and len(msgs) >= 2  # user + assistant

        # Delete
        rd = session.delete(f"{BASE_URL}/api/copilot/sessions/{sid}", headers=auth_headers, timeout=30)
        assert rd.status_code in (200, 204)


# ------------------------- knowledge base -------------------------

class TestKnowledge:
    def test_list_kb(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/kb", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        assert isinstance(items, list) and len(items) >= 6

    def test_kb_ask(self, session, auth_headers):
        r = session.post(f"{BASE_URL}/api/kb/ask", headers=auth_headers,
                         json={"question": "How do I rotate OAuth tokens?"}, timeout=120)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "answer" in data and len(data["answer"]) > 0


# ------------------------- documents -------------------------

class TestDocuments:
    @pytest.fixture(scope="class")
    def uploaded_doc(self, auth_headers):
        files = {"file": ("test_doc.txt", io.BytesIO(b"This is a test runbook. Restart service nginx if 502 errors persist."), "text/plain")}
        headers = {"Authorization": auth_headers["Authorization"]}
        r = requests.post(f"{BASE_URL}/api/documents/upload", headers=headers, files=files, timeout=60)
        assert r.status_code == 200, r.text
        return r.json()

    def test_upload(self, uploaded_doc):
        assert "id" in uploaded_doc
        assert uploaded_doc.get("filename") or uploaded_doc.get("name")

    def test_list(self, session, auth_headers, uploaded_doc):
        r = session.get(f"{BASE_URL}/api/documents", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        docs = r.json()
        assert any(d["id"] == uploaded_doc["id"] for d in docs)

    def test_summarize(self, session, auth_headers, uploaded_doc):
        r = session.post(f"{BASE_URL}/api/documents/{uploaded_doc['id']}/summarize",
                         headers=auth_headers, timeout=120)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "summary" in data and len(data["summary"]) > 0

    def test_ask(self, session, auth_headers, uploaded_doc):
        r = session.post(f"{BASE_URL}/api/documents/{uploaded_doc['id']}/ask",
                         headers=auth_headers, json={"question": "What should I do if 502 errors persist?"},
                         timeout=120)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "answer" in data and len(data["answer"]) > 0


# ------------------------- notifications -------------------------

class TestNotifications:
    def test_list(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/notifications", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_mark_all_and_single(self, session, auth_headers):
        r = session.post(f"{BASE_URL}/api/notifications/read-all", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = session.get(f"{BASE_URL}/api/notifications", headers=auth_headers).json()
        assert all(n.get("read") is True for n in items) or len(items) == 0
        if items:
            nid = items[0]["id"]
            r2 = session.post(f"{BASE_URL}/api/notifications/{nid}/read", headers=auth_headers, timeout=30)
            assert r2.status_code == 200


# ------------------------- org -------------------------

class TestOrg:
    def test_departments(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/org/departments", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert isinstance(r.json(), list) and len(r.json()) >= 1

    def test_employees(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/org/employees", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert isinstance(r.json(), list) and len(r.json()) >= 1


# ------------------------- analytics -------------------------

class TestAnalytics:
    def test_overview(self, session, auth_headers):
        r = session.get(f"{BASE_URL}/api/analytics/overview", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        data = r.json()
        for key in ("kpi", "trends", "severity_dist", "departments_perf", "ai_usage"):
            assert key in data, f"Missing key {key} in analytics response"
        assert isinstance(data["trends"], list) and len(data["trends"]) == 14
