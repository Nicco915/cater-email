"""P2 映射确认 Web 入口测试（staged 提案绑定 + 窄范围源审查表单）。

全部经 TestClient 走真实路由；无任何网络访问。覆盖：
- 批次详情页呈现当前方案上 pending 的 staged 提案（按候选勾选采用）；
- 确认表单随选票提交 staged 提案 id，服务端事务内复核绑定并原子采用；
- 重复提交 staged 提案 → 400；
- 源审查表单列出仍阻断的白名单残留 occurrence（金额/身份冲突不出现）；
- 审查登记经 CSRF/Origin 校验；缺 token 403；登记后生成新方案版本。
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from cater.app.batches import BatchService
from cater.app.web.app import create_app
from cater.app.web.security import COOKIE_NAME, CSRF_FIELD

from batchkit import import_two_ticket
from test_mapping_freeze import _rule_template, kit_mail
from test_source_reviews import _candidate_binding, _inject_issue

BASE_URL = "http://127.0.0.1:8765"


def _client(service) -> TestClient:
    return TestClient(create_app(service), base_url=BASE_URL)


def _csrf(client: TestClient) -> str:
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    signer = client.app.state.session_signer
    session = signer.load(cookie)
    return str(session.get("csrf"))


def _staged_kit_batch(service, tmp_path):
    """经服务公共入口完成 staging 的单票 kit 批次。"""
    from cater.app.registry import current_pins

    result = service.batches.import_eml_bytes(
        kit_mail(), filename="kit.eml", actor="tester")
    batch_id = result["batch"]["id"]
    plan = result["plan"]
    key = result["preview"]["candidates"][0]["candidate_id"]
    service.rule_registry.create_rule(
        rule_key="web_kit_v1", name="web 合成规则",
        mapping_template=_rule_template(),
        applies_to={"kind": "parts", "profile": "parts_invoice_v1"},
        profile_pins=current_pins(["parts_invoice_v1"]),
        actor="operator-1", role="operator", reason="web 测试登记")
    service.rule_registry.review_rule(
        rule_key="web_kit_v1", version=1, action="enable",
        actor="reviewer-1", role="reviewer", reason="合成测试源通过")
    staged = service.mapping_confirm.stage(
        batch_id, plan_id=str(plan["id"]), candidate_key=key,
        rule_key="web_kit_v1", rule_version=1,
        actor="operator-1", reason="web staging")
    return batch_id, plan, key, staged


def test_batch_confirm_with_staged_proposal_web(service, tmp_path):
    batch_id, plan, key, staged = _staged_kit_batch(service, tmp_path)
    with _client(service) as client:
        page = client.get(f"/batches/{batch_id}")
        assert page.status_code == 200
        # 详情页呈现服务端 staged 提案（不含伪造入口：没有 JSON/块编辑框）
        assert staged["proposal_id"][:20] in page.text
        assert 'name="staged_' in page.text

        form = {
            CSRF_FIELD: _csrf(client),
            "plan_id": str(plan["id"]),
            "fingerprint": str(plan["source_fingerprint"]),
            "selected": key,
            f"staged_{key}": staged["proposal_id"],
        }
        response = client.post(
            f"/batches/{batch_id}/confirm", data=form, follow_redirects=False)
        assert response.status_code == 303
        adopted = service.proposal_store.get_proposal(staged["proposal_id"])
        assert adopted["status"] == "adopted"
        assert adopted["decided_by"] == "web-admin"
        outcome = service.batches.require_batch(batch_id)
        assert outcome["status"] == "materialized"


def test_batch_confirm_rejects_duplicate_staged_web(service, tmp_path):
    from urllib.parse import urlencode

    batch_id, plan, key, staged = _staged_kit_batch(service, tmp_path)
    with _client(service) as client:
        client.get(f"/batches/{batch_id}")  # 建立会话与 CSRF
        body = urlencode([
            (CSRF_FIELD, _csrf(client)),
            ("plan_id", str(plan["id"])),
            ("fingerprint", str(plan["source_fingerprint"])),
            ("selected", key),
            (f"staged_{key}", staged["proposal_id"]),
            (f"staged_{key}", staged["proposal_id"]),
        ])
        response = client.post(
            f"/batches/{batch_id}/confirm", content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False)
        assert response.status_code == 400
        assert service.batches.require_batch(batch_id)["status"] == "open"


def test_review_form_and_apply_web(service, monkeypatch):
    """审查表单只列白名单残留 occurrence；登记经 CSRF；缺 token 403。"""
    original = BatchService._run_inspect

    def patched(self, batch_id, *, assignments=None):
        preview = original(self, batch_id, assignments=assignments)
        _inject_issue(preview, code="STALE_BL_INVOICE",
                      filename="a-invoice.xlsx", sheet="Invoice", cell="A1")
        # 金额冲突绝不允许出现在审查表单中
        _inject_issue(preview, code="AMOUNT_MISMATCH",
                      filename="a-invoice.xlsx", sheet="Invoice", cell="G6")
        return preview

    monkeypatch.setattr(BatchService, "_run_inspect", patched)
    batch_id, _ = import_two_ticket(service)
    plan, key, sha = _candidate_binding(service, batch_id, "a-invoice.xlsx")
    with _client(service) as client:
        page = client.get(f"/batches/{batch_id}")
        assert page.status_code == 200
        # 审查表单只携带白名单类别；金额冲突仍在问题列表中显示但绝
        # 不出现可提交的审查表单字段
        assert 'name="code" value="STALE_BL_INVOICE"' in page.text
        assert 'name="code" value="AMOUNT_MISMATCH"' not in page.text
        assert "AMOUNT_MISMATCH" in page.text  # 事实保留展示
        assert 'action="/batches/' + batch_id + '/reviews"' in page.text

        # 缺 CSRF token → 403，零写入
        before = len(service.source_reviews.reviews(batch_id))
        denied = client.post(
            f"/batches/{batch_id}/reviews",
            data={"base_plan_id": str(plan["id"]),
                  "code": "STALE_BL_INVOICE", "candidate": key,
                  "sha256": sha, "sheet": "Invoice", "cell": "A1",
                  "reason": "无 token 应拒绝"},
            follow_redirects=False)
        assert denied.status_code == 403
        assert len(service.source_reviews.reviews(batch_id)) == before

        response = client.post(
            f"/batches/{batch_id}/reviews",
            data={CSRF_FIELD: _csrf(client),
                  "base_plan_id": str(plan["id"]),
                  "code": "STALE_BL_INVOICE", "candidate": key,
                  "sha256": sha, "sheet": "Invoice", "cell": "A1",
                  "reason": "旧 BL 页票号残留，人工核对为历史页脚"},
            follow_redirects=False)
        assert response.status_code == 303
        reviews = service.source_reviews.reviews(batch_id)
        assert len(reviews) == 1
        assert reviews[0]["actor"] == "web-admin"
        # 生成新的不可变方案版本（原 issue 保留 reviewed 元数据，事实不
        # 删除；阻断属性由 issue_effectively_blocking 按审查消除）
        batch = service.batches.require_batch(batch_id)
        assert str(batch["current_plan_id"]) != str(plan["id"])
        preview = json.loads(str(service.batches.require_plan(
            str(batch["current_plan_id"]))["preview_json"]))
        issue = [i for c in preview["candidates"]
                 for i in (c.get("issues") or [])
                 if i.get("code") == "STALE_BL_INVOICE"][0]
        from cater.app.batches import issue_effectively_blocking
        assert not issue_effectively_blocking(issue)
        amount = [i for c in preview["candidates"]
                  for i in (c.get("issues") or [])
                  if i.get("code") == "AMOUNT_MISMATCH"]
        assert amount and all(i["blocking"] for i in amount)
