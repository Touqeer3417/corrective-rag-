"""End-to-end happy path through the real app (offline LLM, in-memory Qdrant)."""
import time



def wait_indexed(client, headers, document_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        doc = client.get(f"/api/v1/documents/{document_id}", headers=headers).json()
        if doc["status"] in ("indexed", "error"):
            return doc
        time.sleep(0.05)
    raise AssertionError("document did not finish indexing")


def test_upload_index_and_chat(client, admin_headers, sample_txt):
    assert client.get("/api/v1/health").status_code == 200
    ready = client.get("/api/v1/ready")
    assert ready.status_code == 200, ready.text

    response = client.post(
        "/api/v1/documents/upload",
        files={"file": ("handbook.txt", sample_txt, "text/plain")},
        headers=admin_headers,
    )
    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "pending" and data["job_id"] and data["document_id"]

    doc = wait_indexed(client, admin_headers, data["document_id"])
    assert doc["status"] == "indexed", doc
    assert doc["chunk_count"] >= 1
    assert doc["job"]["status"] == "succeeded"

    chat = client.post("/api/v1/chat", json={"question": "How many days of annual leave do employees get?"}, headers=admin_headers)
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert "25 days" in body["answer"]
    assert body["citations"] and body["citations"][0]["document_name"] == "handbook.txt"
    assert body["generation_metadata"]["usage"]["stages_ms"]
