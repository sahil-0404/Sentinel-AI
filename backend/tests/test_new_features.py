"""SentinelAI new feature tests: SSE streaming, PDF/DOCX/XLSX parsing, Connectors, WebSocket activity."""
import os
import io
import uuid
import json
import asyncio
import pytest
import requests
import websockets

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
WS_BASE = BASE_URL.replace("https://", "wss://").replace("http://", "ws://")

ADMIN_EMAIL = "admin@sentinelai.io"
ADMIN_PASSWORD = "Sentinel@2026"


@pytest.fixture(scope="module")
def token():
    r = requests.post(f"{BASE_URL}/api/auth/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


# ============================== SSE STREAMING ==============================
class TestSSEStreaming:
    def test_sse_stream_returns_event_stream(self, auth_headers):
        sid = "stream-" + uuid.uuid4().hex[:8]
        url = f"{BASE_URL}/api/copilot/chat/stream"
        with requests.post(url, headers={**auth_headers, "Accept": "text/event-stream"},
                           json={"session_id": sid, "message": "hi briefly"},
                           stream=True, timeout=120) as r:
            assert r.status_code == 200, r.text
            ctype = r.headers.get("content-type", "")
            assert "text/event-stream" in ctype, f"Unexpected ctype: {ctype}"

            events = []
            buffer = ""
            for chunk in r.iter_content(chunk_size=None, decode_unicode=True):
                if not chunk:
                    continue
                buffer += chunk
                while "\n\n" in buffer:
                    raw, buffer = buffer.split("\n\n", 1)
                    ev = {"event": None, "data": None}
                    for line in raw.splitlines():
                        if line.startswith("event:"):
                            ev["event"] = line.split(":", 1)[1].strip()
                        elif line.startswith("data:"):
                            ev["data"] = line.split(":", 1)[1].strip()
                    events.append(ev)
                if any(e["event"] == "done" for e in events):
                    break

            event_types = [e["event"] for e in events]
            assert "start" in event_types, f"missing start: {event_types[:5]}"
            assert "delta" in event_types, f"missing delta events: {event_types[:10]}"
            assert "done" in event_types, f"missing done: {event_types[-5:]}"

            # Reassemble content from deltas
            full = ""
            for e in events:
                if e["event"] == "delta" and e["data"]:
                    try:
                        full += json.loads(e["data"]).get("t", "")
                    except Exception:
                        pass
            assert len(full) > 0, "No content assembled from delta events"

        # Verify persistence
        rs = requests.get(f"{BASE_URL}/api/copilot/sessions/{sid}",
                          headers=auth_headers, timeout=30)
        assert rs.status_code == 200
        msgs = rs.json()
        roles = [m["role"] for m in msgs]
        assert "user" in roles and "assistant" in roles, f"roles={roles}"
        asst = [m for m in msgs if m["role"] == "assistant"]
        assert asst and len(asst[-1]["content"]) > 0, "Assistant content not persisted"


# ============================== DOCUMENT PARSING ==============================
class TestDocParsing:
    def _upload(self, auth_headers, filename, content, mime):
        files = {"file": (filename, io.BytesIO(content), mime)}
        r = requests.post(f"{BASE_URL}/api/documents/upload",
                          headers={"Authorization": auth_headers["Authorization"]},
                          files=files, timeout=60)
        assert r.status_code == 200, r.text
        return r.json()

    def test_upload_txt(self, auth_headers):
        text = b"Plain text runbook contents about latency."
        doc = self._upload(auth_headers, "TEST_plain.txt", text, "text/plain")
        assert doc["char_count"] > 0
        assert "latency" in doc["excerpt"].lower()

    def test_upload_pdf(self, auth_headers):
        from pypdf import PdfWriter
        # generate a tiny pdf with one page containing text via reportlab? Use pypdf's blank page + text not supported directly.
        # Use reportlab-less approach: build with fpdf2? Try minimal valid PDF via fpdf if available else fallback.
        try:
            from fpdf import FPDF
            pdf = FPDF()
            pdf.add_page()
            pdf.set_font("Helvetica", size=12)
            pdf.cell(0, 10, "SentinelAI PDF parse test marker SENTINEL_PDF_OK")
            content = bytes(pdf.output(dest="S"))
        except Exception:
            # Fallback: hand-crafted minimal PDF with text
            content = (
                b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
                b"4 0 obj<</Length 60>>stream\nBT /F1 18 Tf 72 720 Td (SENTINEL_PDF_OK) Tj ET\nendstream endobj\n"
                b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
                b"xref\n0 6\n0000000000 65535 f \n0000000010 00000 n \n0000000053 00000 n \n0000000100 00000 n \n0000000200 00000 n \n0000000300 00000 n \n"
                b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n400\n%%EOF"
            )
        doc = self._upload(auth_headers, "TEST_sample.pdf", content, "application/pdf")
        assert doc["char_count"] > 0, f"char_count not positive: {doc}"
        assert doc["excerpt"], "excerpt empty"

    def test_upload_docx(self, auth_headers):
        import docx
        d = docx.Document()
        d.add_paragraph("SentinelAI DOCX marker SENTINEL_DOCX_OK")
        d.add_paragraph("Second paragraph for testing extraction.")
        buf = io.BytesIO()
        d.save(buf)
        doc = self._upload(auth_headers, "TEST_sample.docx", buf.getvalue(),
                           "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        assert doc["char_count"] > 0
        assert "SENTINEL_DOCX_OK" in doc["excerpt"]

    def test_upload_xlsx(self, auth_headers):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        ws["A1"] = "Name"
        ws["B1"] = "Value"
        ws["A2"] = "SENTINEL_XLSX_OK"
        ws["B2"] = 42
        buf = io.BytesIO()
        wb.save(buf)
        doc = self._upload(auth_headers, "TEST_sample.xlsx", buf.getvalue(),
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        assert doc["char_count"] > 0
        assert "SENTINEL_XLSX_OK" in doc["excerpt"]


# ============================== CONNECTORS ==============================
class TestConnectors:
    EXPECTED = {"pagerduty", "slack", "jira", "github", "datadog", "servicenow"}

    def test_catalog(self, auth_headers):
        r = requests.get(f"{BASE_URL}/api/connectors", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        items = r.json()
        slugs = {c["slug"] for c in items}
        assert self.EXPECTED.issubset(slugs), f"Missing connectors: {self.EXPECTED - slugs}"
        for c in items:
            for k in ("slug", "name", "category", "description", "color", "status"):
                assert k in c, f"missing {k} in {c}"

    def test_pagerduty_connect_test_disconnect(self, auth_headers):
        # Start disconnected baseline
        requests.post(f"{BASE_URL}/api/connectors/pagerduty/disconnect",
                      headers=auth_headers, timeout=30)
        # Test on disconnected should fail
        rt0 = requests.post(f"{BASE_URL}/api/connectors/pagerduty/test",
                            headers=auth_headers, timeout=30)
        assert rt0.status_code == 400

        # Connect
        rc = requests.post(f"{BASE_URL}/api/connectors/pagerduty/connect",
                           headers=auth_headers,
                           json={"api_token": "secret-abc12345", "service_id": "PSVC123"},
                           timeout=30)
        assert rc.status_code == 200 and rc.json().get("ok") is True

        # Verify status connected + token masked
        rg = requests.get(f"{BASE_URL}/api/connectors", headers=auth_headers, timeout=30)
        pd = next(c for c in rg.json() if c["slug"] == "pagerduty")
        assert pd["status"] == "connected"
        assert pd["config"].get("api_token", "").startswith("***"), f"token not masked: {pd['config']}"
        assert pd["config"].get("service_id") == "PSVC123"  # non-secret field stored as-is

        # Test connected
        rt = requests.post(f"{BASE_URL}/api/connectors/pagerduty/test",
                           headers=auth_headers, timeout=30)
        assert rt.status_code == 200
        data = rt.json()
        assert data.get("ok") is True
        assert isinstance(data.get("latency_ms"), int)

        # Disconnect
        rd = requests.post(f"{BASE_URL}/api/connectors/pagerduty/disconnect",
                           headers=auth_headers, timeout=30)
        assert rd.status_code == 200
        rg2 = requests.get(f"{BASE_URL}/api/connectors", headers=auth_headers, timeout=30)
        pd2 = next(c for c in rg2.json() if c["slug"] == "pagerduty")
        assert pd2["status"] == "disconnected"

        # Test after disconnect -> 400
        rt2 = requests.post(f"{BASE_URL}/api/connectors/pagerduty/test",
                            headers=auth_headers, timeout=30)
        assert rt2.status_code == 400


# ============================== ACTIVITY ==============================
class TestActivity:
    def test_simulate_appends(self, auth_headers):
        before = requests.get(f"{BASE_URL}/api/activity", headers=auth_headers).json()
        rs = requests.post(f"{BASE_URL}/api/activity/simulate", headers=auth_headers, timeout=30)
        assert rs.status_code == 200 and rs.json().get("ok") is True
        after = requests.get(f"{BASE_URL}/api/activity", headers=auth_headers).json()
        assert len(after) >= len(before)

    def test_incident_creation_emits_activity(self, auth_headers):
        before = requests.get(f"{BASE_URL}/api/activity", headers=auth_headers).json()
        before_ids = {a["id"] for a in before}
        payload = {"title": "TEST_activity_" + uuid.uuid4().hex[:6],
                   "description": "act test", "severity": "low", "service": "x"}
        ri = requests.post(f"{BASE_URL}/api/incidents", headers=auth_headers, json=payload, timeout=30)
        assert ri.status_code == 200
        after = requests.get(f"{BASE_URL}/api/activity", headers=auth_headers).json()
        new = [a for a in after if a["id"] not in before_ids]
        assert any(payload["title"] in a.get("target", "") for a in new), \
            f"No activity for newly created incident: {new[:3]}"


# ============================== WEBSOCKET ==============================
class TestWebsocket:
    @pytest.mark.asyncio
    async def test_ws_hello_and_broadcast(self, token, auth_headers):
        url = f"{WS_BASE}/api/ws/activity?token={token}"
        async with websockets.connect(url, open_timeout=20, ping_interval=None) as ws:
            hello = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(hello)
            assert msg.get("type") == "hello", f"expected hello, got {msg}"

            # Trigger activity via HTTP from another client
            await asyncio.sleep(0.3)
            r = requests.post(f"{BASE_URL}/api/activity/simulate",
                              headers=auth_headers, timeout=30)
            assert r.status_code == 200

            # Wait for activity frame
            received = None
            for _ in range(10):
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=3)
                except asyncio.TimeoutError:
                    break
                m = json.loads(raw)
                if m.get("type") == "activity":
                    received = m
                    break
            assert received is not None, "Did not receive activity frame within timeout"
            item = received.get("item", {})
            for k in ("id", "ts", "actor", "action", "target", "kind"):
                assert k in item, f"missing {k} in {item}"

    @pytest.mark.asyncio
    async def test_ws_invalid_token_closes(self):
        url = f"{WS_BASE}/api/ws/activity?token=bogus"
        try:
            async with websockets.connect(url, open_timeout=10, ping_interval=None) as ws:
                # Should be closed by server with 4401; recv should raise
                try:
                    await asyncio.wait_for(ws.recv(), timeout=5)
                except Exception:
                    pass
            # If we got here, check close code
            assert ws.close_code in (4401, 1006), f"unexpected close code {ws.close_code}"
        except websockets.exceptions.InvalidStatus as e:
            # server rejected handshake — acceptable
            assert True
        except websockets.exceptions.ConnectionClosed as e:
            assert e.code in (4401, 1006), f"unexpected close code {e.code}"
