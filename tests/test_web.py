from fastapi.testclient import TestClient

from docflow.container import build_container
from docflow.web import create_app

from .conftest import TODAY, FakeExtractor, invoice

AUTH = ("admin", "pw")


def test_upload_processes_in_background_and_returns_data(client, dataset):
    path = sorted(dataset.glob("*.pdf"))[0]
    resp = client.post("/api/documents", files=[("files", (path.name, path.read_bytes()))])
    assert resp.status_code == 202
    doc_id = resp.json()[0]["id"]

    doc = client.get(f"/api/documents/{doc_id}").json()  # background task already ran
    assert doc["status"] in {"auto_approved", "needs_review"}
    assert doc["data"]["invoice_number"] and doc["extractor"] == "baseline:regex"
    assert client.get(f"/api/documents/{doc_id}/pages/1.png").headers["content-type"] == "image/png"


def test_reuploading_the_same_file_is_idempotent(client, pdf_bytes):
    first = client.post("/api/documents", files=[("files", ("a.pdf", pdf_bytes))]).json()[0]
    again = client.post("/api/documents", files=[("files", ("a.pdf", pdf_bytes))]).json()[0]
    assert again["id"] == first["id"] and again["duplicate_upload"]


def test_unsupported_file_type(client):
    resp = client.post("/api/documents", files=[("files", ("notes.docx", b"hello"))])
    assert resp.status_code == 415


def test_api_key_is_enforced_when_configured(settings):
    settings.api_key = "k"
    c = TestClient(create_app(settings, build_container(settings)))
    assert c.get("/api/documents").status_code == 401
    assert c.get("/api/documents", headers={"X-API-Key": "k"}).status_code == 200


def _client_with(settings, *outputs):
    container = build_container(settings, extractor=FakeExtractor(*outputs),
                                today_fn=lambda: TODAY)  # fmt: skip
    return TestClient(create_app(settings, container))


def test_approve_and_reject_over_the_api(settings, pdf_bytes):
    c = _client_with(settings, invoice(total=999.0), invoice(total=999.0))
    doc_id = c.post("/api/documents", files=[("files", ("a.pdf", pdf_bytes))]).json()[0]["id"]
    assert c.get(f"/api/documents/{doc_id}").json()["status"] == "needs_review"

    resp = c.post(f"/api/documents/{doc_id}/approve", json=invoice().model_dump())
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "approved" and body["corrections"][0]["field"] == "total"
    assert c.post(f"/api/documents/{doc_id}/reject", json={"reason": "x"}).status_code == 409


def test_ui_requires_login(client):
    assert client.get("/ui").status_code == 401
    assert client.get("/ui", auth=AUTH).status_code == 200


def test_review_screen_edit_and_approve(settings, pdf_bytes):
    c = _client_with(settings, invoice(invoice_number=None), invoice(invoice_number=None))
    c.post("/ui/upload", auth=AUTH, files=[("files", ("a.pdf", pdf_bytes))])
    page = c.get("/ui/documents/1", auth=AUTH)
    assert "Invoice number is missing." in page.text and 'class="flag"' in page.text

    form = {k: ("" if v is None else str(v)) for k, v in invoice().model_dump().items()
            if k != "line_items"}  # fmt: skip
    for i, item in enumerate(invoice().line_items):
        for k, v in item.model_dump().items():
            form[f"items-{i}-{k}"] = str(v)
    form["items-2-description"] = ""  # blank extra row is ignored
    resp = c.post("/ui/documents/1/approve", auth=AUTH, data=form)
    assert resp.status_code == 200 and "approved" in resp.text
    assert "Reviewer corrections" in resp.text and "INV-2026-0042" in resp.text


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["vendors"] > 0 and body["exporters"] == ["csv"]


def test_review_screen_shows_passed_checks_with_arithmetic(settings, pdf_bytes):
    c = _client_with(settings, invoice(total=1100.0), invoice(total=1100.0))
    c.post("/ui/upload", auth=AUTH, files=[("files", ("a.pdf", pdf_bytes))])
    page = c.get("/ui/documents/1", auth=AUTH).text
    assert "2 lines = 1,000.00, subtotal 1,000.00" in page  # passed check, with numbers
    assert "5% of 1,000.00 = 50.00" in page
    assert "but total is 1100.00" in page  # the failed one, with the reason
    assert "8 passed, 1 needs attention" in page
