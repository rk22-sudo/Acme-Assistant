from fastapi.testclient import TestClient

from app import auth, db
from app.main import app, cache


def test_handbook_cache_is_scoped_to_company(tenant_db, token_for, monkeypatch):
    with db.session_scope() as session:
        company = db.Company(name="Second Company", join_code="SECOND-COMPANY-CODE")
        session.add(company)
        session.flush()
        user = db.User(email="second@example.test", password_hash="test-hash")
        session.add(user)
        session.flush()
        session.add(db.Membership(
            user_id=user.id, company_id=company.id, role="employee", status="active",
        ))
        second_id = user.id
        second_token = auth.create_token(str(user.id))
    first_id = int(auth.verify_token(token_for("E001")))

    calls = []

    async def fake_agent(messages, user_id, **kwargs):
        calls.append((user_id, kwargs))
        return {
            "reply": "A handbook answer [1].",
            "sources": [{
                "n": 1, "title": "Leave", "heading": "Annual leave",
                "url": "https://example.test/leave", "score": 0.9,
            }],
            "tool_calls": [{"name": "search_handbook", "args": {}, "result": {"sources": "text"}}],
            "pending_actions": [],
        }

    monkeypatch.setattr("app.main.run_agent", fake_agent)
    cache.clear()
    client = TestClient(app)
    question = {"messages": [{"role": "user", "content": "What is the annual leave policy?"}]}
    first = client.post("/chat", headers={"Authorization": f"Bearer {token_for('E001')}"}, json=question)
    second = client.post("/chat", headers={"Authorization": f"Bearer {second_token}"}, json=question)
    third = client.post("/chat", headers={"Authorization": f"Bearer {token_for('E001')}"}, json=question)

    assert first.status_code == second.status_code == third.status_code == 200
    assert len(calls) == 2
    assert calls[0] == (first_id, {})
    assert calls[1] == (second_id, {})
    assert third.json()["tool_calls"] == []