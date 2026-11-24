"""LiveFeishuToA5Bridge：A4 第二阶段 LiveGateway 认证答复 → TrustedProductionBridge
的薄桥接适配器（离线可测、零真实网络、零真实凭据）。

契约来源（只读参考，绝不重写其业务逻辑）：
  - ``sources/a4_stage2/live_gateway.py``：``LiveStore`` / ``LiveGateway`` /
    ``Reply``——经白名单 ``allow`` → ``stage_question`` → 人工
    ``approve_outbound`` → ``deliver_outbox``（持久化发送回执
    ``live_delivery.remote_id``）→ 认证用户引用回复 ``answer`` 后，以
    ``decision_mode="user_confirmed"``、``simulated=False`` 把权威答复
    （含 ``feishu_receipt_digest`` 入站回执摘要）写回 a13 ``decision`` 表；
  - ``sources/a4_comm/``：``CommStore``（question_bindings / outbox /
    inbound_events / audit_log）；
  - ``sources/a13_state/a13/``：任务/修订/问题/答复权威状态。

本桥接器只做**薄适配**（duck-typed 注入，主线包不硬依赖 a13/a4 包），并对
LiveGateway 认证链路做**强绑定核验**（Grok 第二阶段独审阻断项闭合）：

  1. 入口首步检查 ``config.external_integration_enabled``（硬默认 False，
     关闭即 fail-closed）、``config.validate()`` 权限红线热路径校验，并
     强制 ``register_trace=True``（调用方不得关闭执行边界追溯登记，
     否则 ``LIVE_TRACE_REQUIRED`` 拒绝）；
  2. **Outbox 审批与投递事实**：``status='sent'`` 且 ``attempts >= 1``
     且 ``audit_log`` 存在 ``outbound_approved``（审批人非空）与
     ``outbound_sent``（``message_id == live_delivery.remote_id``）审计
     行——未审批却篡改状态为 ``sent``、伪造 ``remote_id`` 一律拒绝；
  3. **实时白名单与撤销位重读（放行时强制复核）**：``live_scope ⋈
     live_controls`` 联合启用位必须为 1，且 ``config.feishu.enabled`` 与
     ``config.feishu_sender_allowed(recipient, chat)`` 均为真——已答复后
     再撤销白名单或禁用入口一律 ``LIVE_SCOPE_REVOKED`` 拒绝；
  4. **a13 权威决定按 ``question_id`` 精确绑定**：``decision ⋈ question``
     必须同时满足 ``d.question_id = ? AND q.task_id = ? AND
     d.state='active'``（绝不只按 task_id 取一条），且
     ``simulated=0``、``decision_mode='user_confirmed'``、``option``
     非空且在该题 ``allowed_options`` 内；``structured.
     feishu_receipt_digest`` 必须为 64 位小写十六进制 SHA-256（缺失即
     ``LIVE_RECEIPT_DIGEST_MISSING``——直接 ``HostAPI.submit_answer``
     伪造的决定绝不放行）；
  5. **入站事件与本题回执摘要精确绑定 + 过期复核**：``inbound_events``
     必须精确命中 ``channel=? AND payload_sha256=<本题回执摘要>``（严禁
     仅按通道 ``COUNT(*)>=1``——借用同通道其他题的无关入站行绝不放行），
     且 ``received_at <= binding.expires_at``（超时
     ``LIVE_ANSWER_EXPIRED``），且 ``audit_log`` 存在
     ``answer_accepted``（``actor == outbox.recipient``，detail 中
     ``question_id``/``decision_id``/``message_id ==
     inbound.external_event_id`` 全部一致——伪造入站/错人答复绝不放行）；
  6. 全部核验通过后，从 a13 服务端重读修订事实（``rev_no`` /
     ``source_hash``），组装**不含任何可信声明字段**的外部请求，交由
     :meth:`TrustedProductionBridge.admit_and_execute_external_task`
     完成全部既有强制校验链——服务端重读 revision/decision
     （``user_confirmed`` / ``simulated=0``）、不可信声明扫描、归档字节
     SHA-256 验真、权威答复绑定推导、本票确认事务、可信快照与
     ``BatchOfflineRunner(register_trace=True)`` 执行边界追溯。
     本桥接器**绝不跳过、绝不放宽**其中任何一步（服务端重读/绑定/哈希/
     不可信声明检查全部在 TrustedProductionBridge 内原样执行）。

**写入边界口径（如实区分）**：任何拒绝路径下，业务五表
（``external_task_links`` / ``offline_trace_runs`` / ``tasks`` /
``mail_batches`` / ``mail_messages``）增量严格为 0；而审计表
``external_integration_events`` 会**如实追加**一条 ``live_bridge_rejected``
拒绝审计行（拒绝留痕是设计行为，不属于业务写入）。

本桥接器只读取本地 LiveStore/CommStore/a13 SQLite 状态：**绝不加载真实
飞书 SDK、绝不触碰真实平台凭据、绝不发起任何网络外连**；A4 第二阶段真实
平台联调已由用户在 Codex 窗口独立完成（runtime/a4-comm-entry-20261124/
stage2/RESULT.md），本模块仅消费其离线可测的契约形态。
"""

from __future__ import annotations

import json
import re

from cater.app.external.config import IntegrationConfig, IntegrationConfigError
from cater.app.external.trusted_bridge import (A5BridgeReject,
                                               TrustedProductionBridge)

# feishu_receipt_digest 强格式：64 位小写十六进制 SHA-256。
_RECEIPT_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class A5LiveBridgeReject(IntegrationConfigError):
    """LiveGateway 认证链路核验拒绝（含结构化错误码，业务五表零写入）。"""


class LiveFeishuToA5Bridge:
    """A4 stage2 LiveGateway → A5 TrustedProductionBridge 薄桥接适配器。

    参数全部 duck-typed（主线包不 import a13/a4_comm/live_gateway）：

      - ``config``：:class:`IntegrationConfig`（与 TrustedProductionBridge
        同一实例；``external_integration_enabled`` 硬默认 False）；
      - ``live_gateway``：A4 第二阶段 ``LiveGateway`` 实例（只读其
        ``comm`` 存储、``config`` 白名单与 ``app_id``，绝不调用任何
        传输/网络方法）；
      - ``a13_store``：a13 ``Store``（服务端重读权威答复与修订事实）；
      - ``bridge``：已组装好服务上下文的 :class:`TrustedProductionBridge`。
    """

    def __init__(self, config: IntegrationConfig, *, live_gateway,
                 a13_store, bridge: TrustedProductionBridge):
        self.config = config
        self.gateway = live_gateway
        self.a13 = a13_store
        self.bridge = bridge

    # ---- 审计（与 TrustedProductionBridge 同一 events sink）----

    def _reject(self, code: str, *, external_task_id=None, actor=None,
                message: str, **detail):
        self.bridge.ctx.events.write(
            event_type="live_bridge_rejected",
            external_task_id=external_task_id, actor=actor,
            status="rejected", code=code,
            detail={"reason": message, **detail})
        raise A5LiveBridgeReject(code, message)

    # ---- audit_log 核验助手（只读）----

    def _audit_rows(self, event_type: str) -> list:
        conn = self.gateway.comm.conn
        return conn.execute(
            "SELECT detail, actor FROM audit_log WHERE event_type=?",
            (str(event_type),)).fetchall()

    def _has_approval_audit(self, outbox_id: str) -> bool:
        """Outbox 人工审批事实：audit_log 存在 outbound_approved 且审批人非空。"""
        for row in self._audit_rows("outbound_approved"):
            try:
                detail = json.loads(row["detail"] or "{}")
            except (TypeError, ValueError):
                continue
            if str(detail.get("outbox_id") or "") == str(outbox_id) \
                    and str(row["actor"] or "").strip():
                return True
        return False

    def _has_sent_audit(self, outbox_id: str, remote_id: str) -> bool:
        """投递回执事实：audit_log 存在 outbound_sent 且 message_id 与
        live_delivery.remote_id 精确一致（伪造 remote_id 绝不放行）。"""
        for row in self._audit_rows("outbound_sent"):
            try:
                detail = json.loads(row["detail"] or "{}")
            except (TypeError, ValueError):
                continue
            if str(detail.get("outbox_id") or "") == str(outbox_id) \
                    and str(detail.get("message_id") or "") == str(remote_id):
                return True
        return False

    def _has_answer_accepted_audit(self, *, question_id: str,
                                   decision_id: str, external_event_id: str,
                                   recipient: str) -> bool:
        """认证答复事实：audit_log 存在 answer_accepted 且 actor 为本题
        收件人、question_id / decision_id / message_id 全部一致。"""
        for row in self._audit_rows("answer_accepted"):
            try:
                detail = json.loads(row["detail"] or "{}")
            except (TypeError, ValueError):
                continue
            if str(detail.get("question_id") or "") == str(question_id) \
                    and str(detail.get("decision_id") or "") == str(decision_id) \
                    and str(detail.get("message_id") or "") \
                    == str(external_event_id) \
                    and str(row["actor"] or "") == str(recipient):
                return True
        return False

    # ---- LiveGateway 认证链路强绑定核验（只读本地状态，零网络）----

    def verify_live_confirmed_answer(self, *, question_id: str,
                                     external_task_id: str, rev_no: int,
                                     source_sha256: str, actor: str) -> dict:
        """核验答复确经 LiveGateway 认证链路（审批→投递→平台回执→白名单
        复核→认证引用回复→本题回执摘要精确绑定的入站记录）。

        全部读取本地 CommStore/LiveStore/a13 SQLite 状态；任一环节缺失或
        被直接篡改 SQLite 伪造（未审批改 sent / 伪造 remote_id / 借用无关
        入站行 / 无回执摘要决定 / 答复后撤销白名单）立即拒绝，绝不进入任何
        A5 业务写入（仅如实留痕一条拒绝审计事件）。

        本方法已**合并**原 ``reread_confirmed_option`` 的 a13 权威答复重读：
        决定按 ``question_id`` 精确绑定（绝不只按 task_id 取一条），并强制
        核验 ``feishu_receipt_digest`` 与入站 ``payload_sha256`` 精确一致。
        """
        comm = self.gateway.comm
        # 1) 问题绑定存在且与请求事实一致、状态 answered
        binding = comm.get_binding(str(question_id))
        if binding is None:
            self._reject("LIVE_BINDING_NOT_FOUND",
                         external_task_id=external_task_id, actor=actor,
                         message="问题绑定不存在：答复未经 LiveGateway 认证"
                                 "链路登记")
        if str(binding["task_id"]) != str(external_task_id) \
                or int(binding["rev_no"]) != int(rev_no) \
                or str(binding["source_sha256"]) != str(source_sha256):
            self._reject("LIVE_BINDING_MISMATCH",
                         external_task_id=external_task_id, actor=actor,
                         message="问题绑定与请求 task/rev/source_sha256 不符"
                                 "（服务端绑定事实漂移）")
        if str(binding["status"]) != "answered":
            self._reject("LIVE_ANSWER_NOT_CONFIRMED",
                         external_task_id=external_task_id, actor=actor,
                         message=f"问题绑定状态 {binding['status']} 非 "
                                 "answered：未经认证用户答复确认")
        # 2) Outbox 审批与投递事实（拦截未审批却篡改状态为 sent）
        outbox = comm.get_outbox_by_idem(f"feishu:{question_id}")
        if outbox is None:
            self._reject("LIVE_OUTBOUND_NOT_DELIVERED",
                         external_task_id=external_task_id, actor=actor,
                         message="飞书 Outbox 不存在：问题未经人工审批投递")
        if str(outbox["status"]) != "sent":
            self._reject("LIVE_OUTBOUND_NOT_DELIVERED",
                         external_task_id=external_task_id, actor=actor,
                         message=f"飞书 Outbox 状态 {outbox['status']} 非 "
                                 "sent（未审批/已撤销/投递失败一律拒绝）")
        # 审批人事实：outbound_messages 若带 approved_by 列必须非空；
        # A4 stage2 契约表无该列，审批人以 audit_log outbound_approved 为准。
        if "approved_by" in outbox.keys() \
                and not str(outbox["approved_by"] or "").strip():
            self._reject("LIVE_OUTBOUND_NOT_APPROVED",
                         external_task_id=external_task_id, actor=actor,
                         message="Outbox approved_by 为空却标 sent：未审批"
                                 "篡改状态一律拒绝")
        if int(outbox["attempts"] or 0) < 1:
            self._reject("LIVE_OUTBOUND_NOT_DELIVERED",
                         external_task_id=external_task_id, actor=actor,
                         message="Outbox attempts=0 却标 sent：未经真实投递"
                                 "（篡改状态一律拒绝）")
        if not self._has_approval_audit(str(outbox["outbox_id"])):
            self._reject("LIVE_OUTBOUND_NOT_APPROVED",
                         external_task_id=external_task_id, actor=actor,
                         message="audit_log 无本题 outbound_approved 审批"
                                 "记录（审批人非空）：未审批却标 sent 一律"
                                 "拒绝")
        # 3) live_delivery 平台回执 + outbound_sent 审计精确一致
        delivery = comm.conn.execute(
            "SELECT tenant, chat, remote_id FROM live_delivery"
            " WHERE outbox_id=? AND app_id=?",
            (str(outbox["outbox_id"]), str(self.gateway.app_id))).fetchone()
        if delivery is None or not str(delivery["remote_id"] or ""):
            self._reject("LIVE_RECEIPT_MISSING",
                         external_task_id=external_task_id, actor=actor,
                         message="live_delivery 平台回执缺失：未经真实投递"
                                 "回执确认（未审批/未投递一律拒绝）")
        remote_id = str(delivery["remote_id"])
        if not self._has_sent_audit(str(outbox["outbox_id"]), remote_id):
            self._reject("LIVE_RECEIPT_MISSING",
                         external_task_id=external_task_id, actor=actor,
                         message="audit_log 无匹配 outbound_sent（outbox_id"
                                 " + message_id == remote_id）：remote_id "
                                 "涉嫌伪造，拒绝")
        # 4) 实时白名单与撤销位重读（放行时强制复核，拦截答复后撤销）
        recipient = str(outbox["recipient"])
        tenant = str(delivery["tenant"])
        chat = str(delivery["chat"])
        scope = comm.conn.execute(
            "SELECT s.enabled AND c.enabled FROM live_scope s"
            " JOIN live_controls c USING(app_id)"
            " WHERE s.app_id=? AND s.tenant=? AND s.recipient=? AND s.chat=?",
            (str(self.gateway.app_id), tenant, recipient, chat)).fetchone()
        gateway_config = self.gateway.config
        if scope is None or not bool(scope[0]) \
                or not bool(gateway_config.feishu.enabled) \
                or not gateway_config.feishu_sender_allowed(recipient, chat):
            self._reject("LIVE_SCOPE_REVOKED",
                         external_task_id=external_task_id, actor=actor,
                         message="实时白名单/撤销位复核未通过（live_scope/"
                                 "live_controls 已禁用或飞书入口已关闭）："
                                 "已答复后再撤销一律拒绝",
                         recipient=recipient, chat=chat)
        # 5) a13 权威决定按 question_id 精确绑定（绝不只按 task_id）
        decision = self.a13.one(
            "SELECT d.*, q.allowed_options AS q_allowed_options"
            " FROM decision d JOIN question q"
            " ON q.question_id=d.question_id"
            " WHERE d.question_id=? AND q.task_id=? AND d.state='active'",
            (str(question_id), str(external_task_id)))
        if decision is None:
            self._reject("LIVE_DECISION_NOT_FOUND",
                         external_task_id=external_task_id, actor=actor,
                         message="a13 无本题 active 决定：认证答复未写回")
        if int(decision["simulated"]) != 0:
            self._reject("LIVE_DECISION_SIMULATED",
                         external_task_id=external_task_id, actor=actor,
                         message="simulated=1 决定绝不作为正式批准")
        structured = json.loads(decision["structured"] or "{}")
        if str(structured.get("decision_mode") or "") != "user_confirmed":
            self._reject("LIVE_DECISION_MODE_INVALID",
                         external_task_id=external_task_id, actor=actor,
                         message="decision_mode 非 user_confirmed：拒绝")
        option = str(structured.get("option") or "").strip()
        try:
            allowed = [str(a) for a in json.loads(
                decision["q_allowed_options"] or "[]")]
        except (TypeError, ValueError):
            allowed = []
        if not option or option not in allowed:
            self._reject("LIVE_DECISION_OPTION_INVALID",
                         external_task_id=external_task_id, actor=actor,
                         message=f"权威答复 {option!r} 为空或不在本题允许"
                                 f"选项 {allowed} 内：拒绝")
        # 6) 回执摘要强校验（拦截直接 HostAPI.submit_answer 伪造决定）
        digest = str(structured.get("feishu_receipt_digest") or "")
        if not _RECEIPT_DIGEST_RE.match(digest):
            self._reject("LIVE_RECEIPT_DIGEST_MISSING",
                         external_task_id=external_task_id, actor=actor,
                         message="decision 缺少 64 位小写十六进制 "
                                 "feishu_receipt_digest：非经 LiveGateway "
                                 "answer 认证链路写回（直接 submit_answer "
                                 "伪造一律拒绝）")
        # 7) 入站事件与本题回执摘要精确绑定（严禁仅按通道 COUNT(*)>=1）
        channel = f"feishu-live:{self.gateway.app_id}:{tenant}"
        inbound = comm.conn.execute(
            "SELECT external_event_id, payload_sha256, received_at"
            " FROM inbound_events WHERE channel=? AND payload_sha256=?",
            (channel, digest)).fetchone()
        if inbound is None:
            self._reject("LIVE_INBOUND_MISSING",
                         external_task_id=external_task_id, actor=actor,
                         message="无与本题回执摘要精确匹配的认证入站记录"
                                 "（借用同通道其他题入站行一律拒绝）")
        if float(inbound["received_at"]) > float(binding["expires_at"]):
            self._reject("LIVE_ANSWER_EXPIRED",
                         external_task_id=external_task_id, actor=actor,
                         message=f"入站答复时间 {inbound['received_at']} 超过"
                                 f"绑定过期时间 {binding['expires_at']}：拒绝")
        if not self._has_answer_accepted_audit(
                question_id=str(question_id),
                decision_id=str(decision["decision_id"]),
                external_event_id=str(inbound["external_event_id"]),
                recipient=recipient):
            self._reject("LIVE_ANSWER_AUDIT_MISSING",
                         external_task_id=external_task_id, actor=actor,
                         message="audit_log 无一致 answer_accepted（actor=="
                                 "收件人且 question_id/decision_id/"
                                 "message_id 全对）：伪造入站/错人答复拒绝")
        return {"question_id": str(question_id),
                "outbox_id": str(outbox["outbox_id"]),
                "remote_id": remote_id,
                "tenant": tenant,
                "chat": chat,
                "recipient": recipient,
                "decision_id": str(decision["decision_id"]),
                "receipt_digest": digest,
                "option": option}

    # ---- 入口 ----

    def admit_and_execute(self, *, external_task_id: str, rev_no: int,
                          source_sha256: str, question_id: str,
                          archive_dir, output_dir,
                          candidate_source: dict | None = None,
                          residues=None, historical_bl=None,
                          actor: str = "a5-live-bridge",
                          country: str = "USA",
                          register_trace: bool = True) -> dict:
        """认证答复 → A5 服务端确认事务唯一入口。

        校验顺序（任何 A5 业务表写入之前）：
          1. ``external_integration_enabled`` 总开关 + ``config.validate()``
             权限红线热路径 + ``register_trace`` 必须为 True（调用方不得
             关闭执行边界追溯登记，否则 ``LIVE_TRACE_REQUIRED``）；
          2. LiveGateway 认证链路强绑定核验（绑定 answered / Outbox 审批
             与投递事实 / 平台回执审计一致 / 实时白名单与撤销位复核 /
             a13 决定按 question_id 精确绑定 / 回执摘要与入站精确匹配 /
             过期复核 / answer_accepted 审计一致）；
          3. 交由 TrustedProductionBridge 执行全部既有强制校验链与本票
             确认事务（服务端重读/不可信声明扫描/归档哈希/绑定推导/快照/
             register_trace 追溯，绝不跳过）。

        拒绝路径：业务五表增量严格为 0，``external_integration_events``
        如实追加一条 ``live_bridge_rejected`` 审计行。
        """
        actor = str(actor or "").strip()
        external_task_id = str(external_task_id or "")
        # 1) 总开关 fail-closed + 红线热路径 + 追溯登记强制开启
        if not self.config.external_integration_enabled:
            self._reject("EXTERNAL_INTEGRATION_DISABLED",
                         external_task_id=external_task_id or None,
                         actor=actor,
                         message="external_integration_enabled=False：Live "
                                 "桥接立即 fail-closed")
        self.config.validate()
        if not actor:
            self._reject("ACTOR_REQUIRED",
                         external_task_id=external_task_id or None,
                         actor=actor, message="桥接必须提供真实 actor")
        if register_trace is not True:
            self._reject("LIVE_TRACE_REQUIRED",
                         external_task_id=external_task_id or None,
                         actor=actor,
                         message="Live 桥接强制 register_trace=True：不允许"
                                 "调用方关闭执行边界追溯登记")
        # 2) LiveGateway 认证链路强绑定核验（只读，业务五表零写入）
        live = self.verify_live_confirmed_answer(
            question_id=question_id, external_task_id=external_task_id,
            rev_no=rev_no, source_sha256=source_sha256, actor=actor)
        option = live["option"]
        self.bridge.ctx.events.write(
            event_type="live_bridge_verified",
            external_task_id=external_task_id, actor=actor,
            status="verified", code="OK",
            detail={"question_id": str(question_id),
                    "outbox_id": live["outbox_id"],
                    "authoritative_option": option,
                    "receipt_digest": live["receipt_digest"],
                    "channel": f"feishu-live:{self.gateway.app_id}"})
        # 3) 组装无可信声明的外部请求，交 TrustedProductionBridge 完整链路
        request = {
            "external_task_id": external_task_id,
            "rev_no": int(rev_no),
            "source_sha256": str(source_sha256),
            "candidate_source": dict(candidate_source or {}),
            "residues": list(residues or []),
            "historical_bl": dict(historical_bl or {}),
        }
        try:
            result = self.bridge.admit_and_execute_external_task(
                external_request=request, archive_dir=archive_dir,
                output_dir=output_dir, actor=actor, country=country,
                register_trace=True)
        except A5BridgeReject:
            raise
        result = dict(result)
        result["live"] = {"question_id": str(question_id),
                          "outbox_id": live["outbox_id"],
                          "remote_id": live["remote_id"],
                          "decision_id": live["decision_id"],
                          "receipt_digest": live["receipt_digest"],
                          "authoritative_option": option}
        return result
