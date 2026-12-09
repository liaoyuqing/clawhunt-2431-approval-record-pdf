"""AC4 · 篡改对象存储中的文件后下载返回 500 并产生告警日志。

用 FastAPI TestClient 跑真实接口，覆盖：未篡改 → 200 且 expires_in=300；
篡改 1 字节 → 500 ATTACHMENT_INTEGRITY_FAILED 且告警恰 1 条、预签名 0 次；
篡改后连请求 3 次 → 3 条告警（不合并）；对象被删 → 502 且告警；
无权限 → 404 且读对象 0 次；已 superseded 仍可由负责人下载。
响应体不回显哈希或 object_key。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from sales.api import create_app
from sales.archive import archive_approval_record
from sales.db import new_session
from sales.identity import Actor
from sales.models import SecurityAlert
from tests import fixtures
from tests._evidence import record
from tests.fixtures import internal_ip


def _client(engine, store) -> TestClient:
    return TestClient(create_app(engine=engine, store=store))


def _archive(session, contract, qv, store):
    rec = archive_approval_record(
        session, contract_id=contract.id, quote_version_id=qv.id, store=store,
        actor=Actor(id=fixtures.OWNER_ID),
    )
    session.commit()
    return rec


def _url(contract, rec):
    return f"/api/sales/contracts/{contract.id}/attachments/{rec.id}/download"


def test_ac4_untampered_download_200_expires_300(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    client = _client(session.get_bind(), store)
    resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OWNER_ID})
    assert resp.status_code == 200
    body = resp.json()
    assert body["expires_in"] == 300
    assert body["method"] == "GET"
    assert "url" in body and body["url"].startswith("memory-store://")
    record("untampered_download", tampered=False, http=200, code="OK", alerts=0,
           presign=store.presign_calls, gets=store.get_calls)


def test_ac4_tamper_one_byte_500_and_one_alert_and_zero_presign(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    presign_before = store.presign_calls

    # 篡改对象（改 1 字节）
    data = bytearray(store.objects[rec.object_key])
    data[10] ^= 0xFF
    store.tamper(rec.object_key, bytes(data))

    client = _client(session.get_bind(), store)
    resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OWNER_ID, "x-forwarded-for": internal_ip(41)})
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "ATTACHMENT_INTEGRITY_FAILED"
    # 响应体不回显哈希/object_key
    raw = resp.text
    assert rec.sha256 not in raw
    assert rec.object_key not in raw

    s2 = new_session(session.get_bind())
    alerts = s2.query(SecurityAlert).all()
    assert len(alerts) == 1
    a = alerts[0]
    assert a.alert_type == "ATTACHMENT_INTEGRITY_FAILED"
    assert str(a.attachment_id) == str(rec.id)
    assert str(a.contract_id) == str(contract.id)
    assert a.expected_sha256 == rec.sha256
    assert a.actual_sha256 != rec.sha256 and len(a.actual_sha256) == 64
    assert a.actor_id == fixtures.OWNER_ID
    assert a.client_ip == internal_ip(41)
    s2.close()

    # 预签名调用 0 次（只在成功下载时才会 +1，此刻应保持之前的值）
    assert store.presign_calls == presign_before
    record("tamper_one_byte", tampered=True, http=500, code="ATTACHMENT_INTEGRITY_FAILED",
           alerts=len(alerts), presign=store.presign_calls, gets=store.get_calls)


def test_ac4_tamper_three_requests_three_alerts(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    data = bytearray(store.objects[rec.object_key]); data[0] ^= 0xFF
    store.tamper(rec.object_key, bytes(data))
    client = _client(session.get_bind(), store)
    for _ in range(3):
        resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OWNER_ID})
        assert resp.status_code == 500
    s2 = new_session(session.get_bind())
    assert s2.query(SecurityAlert).filter_by(alert_type="ATTACHMENT_INTEGRITY_FAILED").count() == 3
    s2.close()
    assert store.presign_calls == 0
    record("tamper_three_requests", tampered=True, http=500, code="ATTACHMENT_INTEGRITY_FAILED",
           alerts=3, presign=store.presign_calls, gets=store.get_calls)


def test_ac4_object_missing_502_and_alert(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    store.delete(rec.object_key)
    client = _client(session.get_bind(), store)
    resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OWNER_ID})
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "ATTACHMENT_OBJECT_MISSING"
    s2 = new_session(session.get_bind())
    assert s2.query(SecurityAlert).filter_by(alert_type="ATTACHMENT_OBJECT_MISSING").count() == 1
    s2.close()
    assert store.presign_calls == 0
    record("object_missing", tampered=False, http=502, code="ATTACHMENT_OBJECT_MISSING",
           alerts=1, presign=store.presign_calls, gets=store.get_calls)


def test_ac4_no_permission_404_and_zero_object_reads(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    gets_before = store.get_calls
    client = _client(session.get_bind(), store)
    resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OUTSIDER_ID})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "CONTRACT_NOT_FOUND"
    # 无权限不能读对象
    assert store.get_calls == gets_before
    assert store.presign_calls == 0
    record("no_permission", http=404, code="CONTRACT_NOT_FOUND", gets_delta=store.get_calls - gets_before,
           presign=store.presign_calls)


def test_ac4_superseded_still_downloadable_by_owner(session, store):
    contract = fixtures.make_contract(session, code="HT-AC4-SUP")
    qv1 = fixtures.make_quote(session, contract, quote_no="BJ-SUP", version_no=1, calc_snapshot='{"v":1}')
    session.commit()
    r1 = _archive(session, contract, qv1, store)
    qv2 = fixtures.make_quote(session, contract, quote_no="BJ-SUP", version_no=2, calc_snapshot='{"v":2}')
    session.commit()
    _archive(session, contract, qv2, store)
    client = _client(session.get_bind(), store)
    # 旧（已被 superseded）附件仍可由负责人下载
    resp = client.get(_url(contract, r1), headers={"x-actor-id": fixtures.OWNER_ID})
    assert resp.status_code == 200


def test_ac4_supervisor_and_venue_manager_can_access(session, store, seeded):
    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    client = _client(session.get_bind(), store)
    for who in (fixtures.SUPERVISOR_ID, fixtures.VENUE_MANAGER_ID):
        resp = client.get(_url(contract, rec), headers={"x-actor-id": who})
        assert resp.status_code == 200

def test_ac4_dev_header_disabled_401_and_object_untouched(session, store, seeded, monkeypatch):
    """未开 SALES_DEV_ACTOR 时，请求头身份必须不被信任：401 且对象 0 次读取。"""

    contract, qv = seeded
    rec = _archive(session, contract, qv, store)
    monkeypatch.delenv("SALES_DEV_ACTOR", raising=False)

    client = _client(session.get_bind(), store)
    gets_before = store.get_calls
    presign_before = store.presign_calls

    resp = client.get(_url(contract, rec), headers={"x-actor-id": fixtures.OWNER_ID})
    body = resp.json()
    gets_delta = store.get_calls - gets_before
    presign_delta = store.presign_calls - presign_before

    record(
        "dev_header_disabled_401",
        http=resp.status_code,
        code=body.get("error", {}).get("code"),
        header_ignored=True,
        gets_delta=gets_delta,
        presign_delta=presign_delta,
    )

    assert resp.status_code == 401
    assert body["error"]["code"] == "UNAUTHENTICATED"
    assert "hash" not in resp.text.lower()
    assert gets_delta == 0, "未认证请求不得读取对象存储"
    assert presign_delta == 0, "未认证请求不得签发预签名 URL"
