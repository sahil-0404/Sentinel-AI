"""SentinelAI iteration-3 backend tests:
- /incidents/{id}/memory  (Enterprise Memory Engine — flagship)
- /incidents/{id}/rca-structured
- /incidents/{id}/executive-report
- /analytics/heatmap
- /documents/{id}/insights
- /copilot/suggest-actions
"""
import io
import os
import uuid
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


@pytest.fixture(scope="module")
def auth_headers():
    r = requests.post(f"{BASE_URL}/api/auth/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def first_incident_id(auth_headers):
    r = requests.get(f"{BASE_URL}/api/incidents", headers=auth_headers, timeout=30)
    assert r.status_code == 200 and isinstance(r.json(), list) and r.json()
    return r.json()[0]["id"]


# ============== Enterprise Memory Engine ==============
class TestEnterpriseMemory:
    def test_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/incidents/anything/memory", timeout=20)
        assert r.status_code == 401

    def test_memory_shape_for_seeded_incident(self, auth_headers, first_incident_id):
        r = requests.get(f"{BASE_URL}/api/incidents/{first_incident_id}/memory",
                         headers=auth_headers, timeout=60)
        assert r.status_code == 200, r.text
        data = r.json()

        for k in ("similar_incidents", "kb_articles", "documents",
                  "engineers", "recommended_resolution",
                  "confidence", "estimated_time_to_resolve_min",
                  "success_rate_pct"):
            assert k in data, f"missing key {k}"

        assert isinstance(data["similar_incidents"], list)
        assert isinstance(data["kb_articles"], list)
        assert isinstance(data["documents"], list)
        assert isinstance(data["engineers"], list)
        assert isinstance(data["confidence"], (int, float)) and 0 <= data["confidence"] <= 1
        assert isinstance(data["estimated_time_to_resolve_min"], int) and data["estimated_time_to_resolve_min"] > 0
        assert isinstance(data["success_rate_pct"], int) and 0 <= data["success_rate_pct"] <= 100

        # similar_incidents match_score 30-99
        for s in data["similar_incidents"]:
            assert "match_score" in s and 30 <= s["match_score"] <= 99
            assert "id" in s and "title" in s

        rec = data["recommended_resolution"]
        if rec is not None:
            assert "resolution" in rec and "confidence" in rec

    def test_memory_404_for_missing(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/incidents/nonexistent-xyz/memory",
                         headers=auth_headers, timeout=20)
        assert r.status_code == 404

    def test_memory_null_path_for_new_incident(self, auth_headers):
        # Creating a brand new incident with unique tags — no resolved peers => recommended_resolution may be null
        payload = {
            "title": "TEST_iter3_unique_" + uuid.uuid4().hex[:6],
            "description": "Unique synthetic incident for null-rec test.",
            "severity": "low",
            "service": "synthetic-svc-" + uuid.uuid4().hex[:6],
            "tags": ["zzz-" + uuid.uuid4().hex[:4]],
        }
        ri = requests.post(f"{BASE_URL}/api/incidents", headers=auth_headers,
                           json=payload, timeout=30)
        assert ri.status_code == 200
        iid = ri.json()["id"]
        r = requests.get(f"{BASE_URL}/api/incidents/{iid}/memory",
                         headers=auth_headers, timeout=60)
        assert r.status_code == 200
        data = r.json()
        # null-rec path: still populated confidence + eta
        assert data["confidence"] > 0
        assert data["estimated_time_to_resolve_min"] > 0


# ============== Structured RCA ==============
class TestStructuredRCA:
    def test_structured_rca(self, auth_headers, first_incident_id):
        r = requests.post(f"{BASE_URL}/api/incidents/{first_incident_id}/rca-structured",
                          headers=auth_headers, timeout=180)
        assert r.status_code == 200, r.text
        data = r.json()
        for k in ("problem_summary", "affected_services", "timeline_summary",
                  "possible_causes", "suggested_resolution", "preventive_actions",
                  "confidence", "estimated_time_to_resolve_min", "executive_summary"):
            assert k in data, f"missing key {k}: {list(data.keys())}"
        assert isinstance(data["problem_summary"], str)
        assert isinstance(data["affected_services"], list)
        assert isinstance(data["possible_causes"], list) and len(data["possible_causes"]) >= 1
        pc = data["possible_causes"][0]
        for k in ("cause", "likelihood", "evidence"):
            assert k in pc
        assert isinstance(data["suggested_resolution"], list) and all(isinstance(s, str) for s in data["suggested_resolution"])
        assert isinstance(data["preventive_actions"], list)
        assert 0 <= float(data["confidence"]) <= 1
        assert int(data["estimated_time_to_resolve_min"]) > 0
        assert isinstance(data["executive_summary"], str) and len(data["executive_summary"]) > 0

        # Verify persistence on incident
        gi = requests.get(f"{BASE_URL}/api/incidents/{first_incident_id}",
                         headers=auth_headers, timeout=30)
        assert gi.status_code == 200
        assert "rca_structured" in gi.json()


# ============== Executive Report ==============
class TestExecutiveReport:
    def test_executive_report(self, auth_headers, first_incident_id):
        r = requests.post(f"{BASE_URL}/api/incidents/{first_incident_id}/executive-report",
                          headers=auth_headers, timeout=180)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "report" in data and isinstance(data["report"], str) and len(data["report"]) > 50


# ============== Heatmap ==============
class TestHeatmap:
    def test_heatmap_shape(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/analytics/heatmap", headers=auth_headers, timeout=30)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["days"] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        assert data["hours"] == list(range(24))
        grid = data["grid"]
        assert len(grid) == 7
        for row in grid:
            assert len(row) == 24
            for cell in row:
                assert isinstance(cell, int) and cell >= 0


# ============== Document Insights ==============
class TestDocumentInsights:
    def test_insights_for_uploaded_doc(self, auth_headers):
        text = (b"Production outage on payments-api caused 5xx errors. "
                b"Customers in EU-WEST-1 experienced checkout latency. "
                b"Database replica lag and Kafka backpressure observed.")
        files = {"file": ("TEST_iter3_doc.txt", io.BytesIO(text), "text/plain")}
        ru = requests.post(f"{BASE_URL}/api/documents/upload",
                           headers={"Authorization": auth_headers["Authorization"]},
                           files=files, timeout=60)
        assert ru.status_code == 200, ru.text
        did = ru.json()["id"]

        r = requests.post(f"{BASE_URL}/api/documents/{did}/insights",
                          headers=auth_headers, timeout=180)
        assert r.status_code == 200, r.text
        data = r.json()
        for k in ("keywords", "entities", "auto_tags", "sentiment",
                  "confidence", "related_incidents"):
            assert k in data, f"missing {k}"
        assert isinstance(data["keywords"], list)
        assert isinstance(data["entities"], list)
        for e in data["entities"]:
            assert "text" in e and "type" in e
        assert isinstance(data["auto_tags"], list)
        assert data["sentiment"] in ("positive", "neutral", "negative")
        assert 0 <= float(data["confidence"]) <= 1
        assert isinstance(data["related_incidents"], list)


# ============== Copilot Suggested Actions ==============
class TestSuggestActions:
    def test_suggest_actions(self, auth_headers):
        r = requests.post(f"{BASE_URL}/api/copilot/suggest-actions",
                          headers=auth_headers,
                          json={"text": "investigate auth-service errors"},
                          timeout=60)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "actions" in data
        actions = data["actions"]
        assert isinstance(actions, list) and 1 <= len(actions) <= 4
        for a in actions:
            assert "label" in a and "intent" in a
            assert isinstance(a["label"], str) and isinstance(a["intent"], str)


# ============== Regression smoke ==============
class TestRegressionSmoke:
    def test_me(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/auth/me", headers=auth_headers, timeout=20)
        assert r.status_code == 200

    def test_analytics_overview(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/analytics/overview", headers=auth_headers, timeout=20)
        assert r.status_code == 200
        assert "kpi" in r.json()

    def test_kb_list(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/kb", headers=auth_headers, timeout=20)
        assert r.status_code == 200 and isinstance(r.json(), list)

    def test_connectors_list(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/connectors", headers=auth_headers, timeout=20)
        assert r.status_code == 200 and len(r.json()) >= 6

    def test_similar(self, auth_headers, first_incident_id):
        r = requests.get(f"{BASE_URL}/api/incidents/{first_incident_id}/similar",
                         headers=auth_headers, timeout=30)
        assert r.status_code == 200 and isinstance(r.json(), list)

    def test_rca_legacy(self, auth_headers, first_incident_id):
        r = requests.post(f"{BASE_URL}/api/incidents/{first_incident_id}/rca",
                          headers=auth_headers, timeout=120)
        assert r.status_code == 200 and "rca" in r.json()
