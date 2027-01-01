import json

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp.client.client import Client

from assistant import db, limits, main
from assistant.mcp_server import server


def call(name, **arguments):
    async def work():
        async with Client(server) as client:
            return await client.call_tool(name, arguments)
    result = anyio.run(work)
    return result.is_error, result.content[0].text


@pytest.fixture(autouse=True)
def no_usage():
    with db.owner().connection() as conn:
        conn.execute("TRUNCATE app.usage")


def test_a_client_can_propose_but_not_approve():
    async def work():
        async with Client(server) as client:
            return (await client.list_tools()).tools
    tools = {tool.name: tool for tool in anyio.run(work)}
    assert set(tools) == {"query_loans", "search_policies", "list_requests", "read_request", "check_action", "propose_action"}
    assert [name for name, tool in tools.items() if not tool.annotations.read_only_hint] == ["propose_action"]


def test_reading():
    assert json.loads(call("query_loans", sql="SELECT count(*) AS n FROM loans")[1])["rows"] == [[500]]
    assert "not available" in call("query_loans", sql="SELECT * FROM cases.requests")[1]
    assert len(json.loads(call("list_requests")[1])["requests"]) == 12
    assert json.loads(call("read_request", request_id=1)[1])["loan"]["loan_id"] == 164
    assert call("read_request", request_id=99)[0]


def test_a_proposal_waits_for_a_person():
    good = {"request_id": 1, "action": "waive_late_fee", "installment": 19, "evidence": ["take the fee off"],
            "explanation": "One fee and no waivers.", "reply": "Hi Marcus, we removed the $16.60 fee."}
    failed, text = call("propose_action", **good | {"installment": 18})
    assert failed and "The installment has a late fee" in text
    failed, text = call("propose_action", **good)
    answer = json.loads(text)
    assert not failed and answer["status"] == "waiting for a person"
    session = answer["review_page"].split("session=")[1]
    state = TestClient(main.app).get("/requests/1", headers={"X-Session": session}).json()
    assert state["proposal"]["source"] == "mcp" and state["proposal"]["status"] == "pending"


def test_the_daily_limit(monkeypatch):
    monkeypatch.setattr(limits, "MCP_CALLS_PER_DAY", 1)
    assert not call("list_requests")[0]
    failed, text = call("list_requests")
    assert failed and "limit" in text


def test_the_same_server_over_http():
    with TestClient(main.app, base_url="http://127.0.0.1:8000") as client:
        headers = {"accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
        answer = client.post("/mcp", json=body, headers=headers)
        assert answer.status_code == 200 and answer.json()["result"]["serverInfo"]["name"] == "loan-assistant"
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_policies", "arguments": {"topic": "late fee"}}}
        assert "late-fees" in client.post("/mcp", json=body, headers=headers | {"mcp-protocol-version": "2025-06-18"}).text
        assert client.post("/mcp", json=body, headers=headers | {"host": "attacker.example"}).status_code == 421
