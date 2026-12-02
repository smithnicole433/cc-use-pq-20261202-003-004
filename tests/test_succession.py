"""第 004 题：有限承继协议的登记、双方证明、逐单认可、临界切换与查账隔离。

合成名册在既有 demo-carrier（原承运方）之外新增独立法人 north-carrier
（新承运方）及其调度、司机、照护员、审计员和车辆；support 还提供了
other-carrier、备用资源与 far-region 所需的交叉核对素材。
"""

import json
from threading import Thread

from transferdesk.client import Client
from transferdesk.http_gateway import Server
from support import EPOCH, PATIENT, OTHER, PLAN, TRIP, Scenario

SUCCESSOR = "north-carrier"
NEW_DESK = "north-desk"
NEW_DRIVER = "north-driver"
NEW_ESCORT = "north-escort"
NEW_AUDITOR = "north-auditor"
AGREEMENT = "succ-main"


class SuccessionScenario(Scenario):
    def setUp(self):
        super().setUp()
        manifest = {
            "employers": [
                {"code": SUCCESSOR, "label": "北辰承继中心", "kind": "carrier",
                 "region": "demo-region"},
            ],
            "workers": [
                {"code": NEW_DESK, "employer": SUCCESSOR, "role": "dispatcher",
                 "display": "新方调度负责人"},
                {"code": NEW_DRIVER, "employer": SUCCESSOR, "role": "driver",
                 "display": "新方司机"},
                {"code": NEW_ESCORT, "employer": SUCCESSOR, "role": "escort",
                 "display": "新方随车照护员"},
                {"code": NEW_AUDITOR, "employer": SUCCESSOR, "role": "auditor",
                 "display": "新方审计员"},
            ],
            "vehicles": [
                {"code": "north-van", "carrier": SUCCESSOR, "label": "新方照护车",
                 "capabilities": ["wheelchair", "stretcher", "lift"]},
            ],
            "worker_certificates": [
                {"code": "cert-" + code, "worker": code,
                 "start": EPOCH - 3600, "finish": EPOCH + 30 * 86_400}
                for code in (NEW_DESK, NEW_DRIVER, NEW_ESCORT, NEW_AUDITOR)
            ],
            "vehicle_certificates": [
                {"code": "cert-north-van", "vehicle": "north-van",
                 "start": EPOCH - 3600, "finish": EPOCH + 30 * 86_400},
            ],
        }
        self.gateway.import_roster(manifest)
        for code in (NEW_DESK, NEW_DRIVER, NEW_ESCORT, NEW_AUDITOR):
            self.badges[code] = self.badge(code)

    # -- 承继专用办理助手 --------------------------------------------------

    def agreement_doc(self, code=AGREEMENT, trips=(TRIP,), effective_offset=600, **over):
        return {
            "code": code, "origin": "demo-carrier", "successor": SUCCESSOR,
            "region": "demo-region", "effective_at": self.clock() + effective_offset,
            "trips": list(trips), **over,
        }

    def register_agreement(self, who="carrier-desk", doc=None, request_id=None):
        return self.act(who, "register-succession", doc or self.agreement_doc(), request_id)

    def certify(self, who, code=AGREEMENT, request_id=None):
        return self.act(who, "certify-succession", {"agreement": code}, request_id)

    def setup_agreed(self, code=AGREEMENT, trips=(TRIP,), effective_offset=600):
        doc = self.agreement_doc(code, trips, effective_offset)
        registered = self.register_agreement("carrier-desk", doc)
        first = self.certify("carrier-desk", code)
        second = self.certify(NEW_DESK, code)
        return doc, registered, first, second

    def consent(self, who="ward-planner", code=AGREEMENT, trip=TRIP, version=None,
                request_id=None):
        if version is None:
            version = self.inspect_trip("ward-planner", trip)["version"]
        return self.act(who, "consent-succession",
                        {"agreement": code, "trip": trip, "version": version}, request_id)

    def withdraw_consent(self, version, code=AGREEMENT, trip=TRIP,
                         reason="出发医院重新评估本单", who="ward-planner", request_id=None):
        return self.act(who, "withdraw-succession-consent", {
            "agreement": code, "trip": trip, "version": version, "reason": reason}, request_id)

    def switch(self, version, who=NEW_DESK, code=AGREEMENT, trip=TRIP, request_id=None):
        return self.act(who, "switch-succession-trip", {
            "agreement": code, "trip": trip, "version": version}, request_id)

    def prep(self, who=NEW_DESK, code=AGREEMENT, trip=TRIP, plan="prep-north-1", **names):
        body = {"agreement": code, "trip": trip, "plan": plan,
                "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"}
        body.update(names)
        return self.act(who, "prepare-succession-crew", body)

    def appoint_new(self, version, plan="new-plan-1", trip=TRIP, **names):
        body = {"trip": trip, "version": version, "plan": plan,
                "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"}
        body.update(names)
        return self.act(NEW_DESK, "assign-crew", body)

    def all_audit(self, who):
        items, after = [], 0
        while True:
            page = self.act(who, "view-audit", {"after": after, "limit": 80})
            items.extend(page["items"])
            if page["next_after"] is None:
                return items
            after = page["next_after"]

    def audit_subjects(self, who, action=None):
        rows = self.all_audit(who)
        if action is not None:
            rows = [row for row in rows if row["action"] == action]
        return [row["subject"] for row in rows]

    def audit_has(self, who, action, subject=None, **fact_contains):
        for row in self.all_audit(who):
            if row["action"] != action:
                continue
            if subject is not None and row["subject"] != subject:
                continue
            facts = row["facts"]
            if all(facts.get(key) == value for key, value in fact_contains.items()):
                return True
        return False

    def assertNoAlias(self, value):
        encoded = json.dumps(value, ensure_ascii=False)
        self.assertNotIn(PATIENT, encoded)
        self.assertNotIn(OTHER, encoded)


class AgreementRegistration(SuccessionScenario):
    def test_registration_and_dual_certification_enforce_parties_region_and_scope(self):
        self.new_trip()
        # 第三方承运机构的调度负责人不能证明本协议。
        self.register_agreement()
        self.fault("forbidden", self.certify, "other-dispatcher", AGREEMENT)
        # 只有双方各自证明后协议才成立；同侧重复证明被拒绝。
        first = self.certify("carrier-desk")
        self.assertEqual(first["status"], "draft")
        self.assertEqual(first["certified_sides"], ["origin"])
        self.fault("succession_already_certified", self.certify, "carrier-desk")
        second = self.certify(NEW_DESK)
        self.assertEqual(second["status"], "agreed")
        self.assertEqual(set(second["certified_sides"]), {"origin", "successor"})
        view = self.act(NEW_AUDITOR, "view-succession", {"agreement": AGREEMENT})
        self.assertEqual(view["status"], "agreed")
        self.assertEqual({c["side"] for c in view["certifications"]}, {"origin", "successor"})
        self.assertEqual(view["entries"][0]["state"], "listed")
        self.assertNoAlias(view)
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_registration_rejects_unknown_carrier_mismatched_region_and_overlapping_scope(self):
        self.new_trip()
        # 协议编号不可重复。
        self.register_agreement(request_id="reg-first")
        self.fault("succession_exists", self.register_agreement, request_id="reg-second")
        # 同一预约不能同时进入另一份未终结协议。
        self.fault("succession_scope_overlap", self.register_agreement,
                   doc=self.agreement_doc(code="succ-overlap", successor="other-carrier"))
        # 新方与原方不在同一服务区：协议不能跨服务区扩大。
        self.gateway.import_roster({"employers": [
            {"code": "far-carrier", "label": "远方承运", "kind": "carrier", "region": "far-region"},
        ]})
        self.fault("succession_region", self.register_agreement,
                   doc=self.agreement_doc(code="succ-far", successor="far-carrier"))
        # 登记本身必须由调度岗位办理。
        self.fault("forbidden", self.act, "ward-planner", "register-succession",
                   self.agreement_doc(code="succ-planner"))
        self.fault("forbidden", self.act, NEW_DRIVER, "register-succession",
                   self.agreement_doc(code="succ-driver"))
        # 预约必须真实存在且当前由原承运方承担。
        self.fault("not_found", self.register_agreement,
                   doc=self.agreement_doc(code="succ-missing", trips=("ghost-trip",)))
        self.assertTrue(self.gateway.inspect()["ok"])


class PreEffectiveBoundary(SuccessionScenario):
    def test_new_party_prepare_summary_and_own_crew_without_alias_or_original_identity(self):
        self.new_trip()
        self.setup_agreed(effective_offset=3600)

        # 生效前新方只能看到概要：无患者代号、无指定接收人。
        appointments = self.act(NEW_DESK, "list-succession-appointments", {})
        self.assertEqual(len(appointments["items"]), 1)
        entry = appointments["items"][0]
        self.assertEqual(entry["trip"], TRIP)
        self.assertEqual(entry["current_carrier"], "demo-carrier")
        self.assertFalse(entry["effective"])
        self.assertNotIn("patient_alias", entry)
        self.assertNotIn("receiver", entry)
        self.assertNoAlias(appointments)
        summary_page = self.act(NEW_AUDITOR, "list-successions", {"limit": 10})
        self.assertEqual(summary_page["items"][0]["agreement"], AGREEMENT)
        self.assertNoAlias(summary_page)

        # 非调度/审计/预约岗位看不到协议清单与详情。
        self.assertEqual(self.act(NEW_DRIVER, "list-successions", {})["items"], [])
        self.assertEqual(self.act(NEW_DRIVER, "list-succession-appointments", {})["items"], [])
        self.fault("not_found", self.act, NEW_DRIVER, "view-succession", {"agreement": AGREEMENT})
        # 新方在切换前不能用普通查单入口读到原方预约全文。
        self.fault("not_found", self.inspect_trip, NEW_DESK)
        self.assertEqual(self.act(NEW_DESK, "list-trips", {})["items"], [])

        # 新方可以用自己的人员车辆准备独立班组。
        prep = self.prep()
        self.assertEqual(prep["status"], "prepared")
        view = self.act(NEW_DESK, "view-succession", {"agreement": AGREEMENT})
        self.assertEqual(view["entries"][0]["preps"][0]["code"], "prep-north-1")

        # 不得借用原机构人员身份或车辆资格。
        self.fault("forbidden", self.prep, plan="prep-bad-driver", driver="carrier-driver")
        self.fault("forbidden", self.prep, plan="prep-bad-escort", escort="carrier-escort")
        self.fault("forbidden", self.prep, plan="prep-bad-van", vehicle="demo-van")
        self.fault("forbidden", self.prep, plan="prep-small-van", vehicle="small-van")
        # 准备班组同样遵守资源独占。
        self.fault("resource_reserved", self.prep, plan="prep-duplicate")

        # 没有出发方认可时不能切换；生效前即使认可也被临界点挡住（见临界测试）。
        self.fault("succession_consent_required", self.switch, 1)
        # 新方身份不能直接对原方预约派遣。
        self.fault("forbidden", self.appoint_new, 1)

        # 等待期间原机构照常办理自己的派遣与到岗确认。
        assigned = self.assign()
        self.assertEqual(assigned["stage"], "assigned")
        self.affirm("carrier-driver")
        ready = self.affirm("carrier-escort")
        self.assertEqual(ready["stage"], "ready")

        # 历史读取按实际责任事实隔离：新方审计看不到原方预约事件与回执。
        new_actions = self.audit_subjects(NEW_AUDITOR)
        self.assertIn(AGREEMENT, new_actions)  # succession_registered 的 subject 是协议号
        self.assertNotIn(TRIP, self.audit_subjects(NEW_AUDITOR, "trip_requested"))
        self.assertNotIn(PLAN, self.audit_subjects(NEW_AUDITOR, "plan_assigned"))
        self.fault("not_found", self.act, NEW_AUDITOR, "list-receipts", {"trip": TRIP})
        origin_subjects = self.audit_subjects("carrier-auditor")
        self.assertIn(TRIP, self.audit_subjects("carrier-auditor", "trip_requested"))
        self.assertIn(PLAN, self.audit_subjects("carrier-auditor", "plan_assigned"))
        self.assertIn(AGREEMENT, origin_subjects)
        self.assertTrue(self.gateway.inspect()["ok"])


class EffectiveBoundaryAndHandover(SuccessionScenario):
    def test_boundary_consent_then_exact_effective_point_switches_identity_and_chain(self):
        self.new_trip()
        # 原方在协议等待前已有完整派遣和一笔待签认的起运交接。
        self.assign(version=1)
        self.affirm("carrier-driver")
        ready = self.affirm("carrier-escort")
        self.assertEqual(ready["version"], 3)
        opened = self.open("ward-assister", ready["version"], "pickup", "origin-pending")
        self.assertEqual(opened["counterpart"], "carrier-escort")

        self.setup_agreed(effective_offset=600)
        # 新方在生效前先准备独立班组。
        self.prep()
        # 出发方预约人单独认可本单（可早于生效时点）。
        consented = self.consent(version=3)
        self.assertFalse(consented["effective"])

        # 临界点之前：差一秒都不行。
        self.fault("succession_not_effective", self.switch, 3)
        self.clock.advance(599)
        self.fault("succession_not_effective", self.switch, 3)
        # 恰好到达生效时点（半开区间含起点）：切换成功。
        self.clock.advance(1)
        switched = self.switch(3, request_id="switch-main")
        self.assertEqual(switched["state"], "switched")
        self.assertEqual(switched["carrier"], SUCCESSOR)
        self.assertEqual(switched["version"], 4)
        self.assertEqual(switched["origin_plan_closed"], PLAN)
        # 同一请求编号重试只返回当时结果，不产生第二次切换或版本跳动。
        self.assertEqual(self.switch(3, request_id="switch-main"), switched)
        self.assertEqual(self.inspect_trip("ward-planner")["version"], 4)

        # 原派遣的待签认已随切换明确作废，原方身份立即失去操作权。
        self.fault("ceremony_ended", self.confirm, "carrier-escort", "origin-pending")
        self.fault("forbidden", self.assign, version=4)
        self.fault("no_plan", self.affirm, "carrier-escort", TRIP, PLAN)
        self.assertTrue(self.audit_has(
            "carrier-auditor", "succession_switched", subject=AGREEMENT,
            origin_plan_closed=PLAN, version=4))

        # 切换后新身份才可派遣，并用自己的班组完成起运与到达。
        appointed = self.appoint_new(4)
        self.assertEqual(appointed["version"], 5)
        self.affirm(NEW_DRIVER, TRIP, "new-plan-1")
        ready_new = self.affirm(NEW_ESCORT, TRIP, "new-plan-1")
        self.assertEqual(ready_new["stage"], "ready")
        pickup_open = self.open("ward-assister", ready_new["version"], "pickup", "north-pickup")
        pickup = self.confirm(NEW_ESCORT, pickup_open["ceremony"])
        self.assertEqual(pickup["to_employer"], SUCCESSOR)
        with self.database.transaction() as cx:
            frozen = cx.execute(
                "SELECT carrier,from_employer,to_employer FROM custody_receipts WHERE ceremony=?",
                (pickup["ceremony"],),
            ).fetchone()
        self.assertEqual(frozen["carrier"], SUCCESSOR)
        self.assertEqual(frozen["from_employer"], "demo-facility")
        self.assertEqual(frozen["to_employer"], SUCCESSOR)
        # 患者代号只在最相关环节向有权交接者显示。
        self.assertEqual(self.inspect_trip(NEW_ESCORT)["patient_alias"], PATIENT)
        self.assertNotIn("patient_alias", self.inspect_trip(NEW_DESK))
        self.assertEqual(self.inspect_trip("ward-planner")["patient_alias"], PATIENT)

        arrival_open = self.open(NEW_ESCORT, pickup["new_version"], "arrival", "north-arrival")
        final = self.confirm("home-receiver", arrival_open["ceremony"])
        self.assertEqual(final["to_employer"], "demo-home")
        self.assertEqual(self.inspect_trip()["stage"], "delivered")

        # 查账隔离：各方只能按实际承担事实看到事件与派遣主体。
        origin_subjects = self.audit_subjects("carrier-auditor")
        new_subjects = self.audit_subjects(NEW_AUDITOR)
        hospital_subjects = self.audit_subjects("facility-auditor")
        self.assertIn(PLAN, self.audit_subjects("carrier-auditor", "plan_assigned"))
        self.assertNotIn("new-plan-1", origin_subjects)
        self.assertIn("new-plan-1", self.audit_subjects(NEW_AUDITOR, "plan_assigned"))
        self.assertNotIn(TRIP, self.audit_subjects(NEW_AUDITOR, "trip_requested"))
        self.assertIn("new-plan-1", hospital_subjects)
        self.assertIn(PLAN, hospital_subjects)
        # 切换前原方名下没有冻结回执，原方审计不能读到新方回执清单。
        self.fault("not_found", self.act, "carrier-auditor", "list-receipts", {"trip": TRIP})
        # 但双边协议记录对双方审计员完整可查。
        origin_view = self.act("carrier-auditor", "view-succession", {"agreement": AGREEMENT})
        self.assertEqual(origin_view["entries"][0]["switch"]["origin_plan_closed"], PLAN)
        new_view = self.act(NEW_AUDITOR, "view-succession", {"agreement": AGREEMENT})
        self.assertEqual(new_view["entries"][0]["state"], "switched")
        self.assertTrue(self.gateway.inspect()["ok"])


class OriginContinuesDuringWaiting(SuccessionScenario):
    def test_origin_departure_before_effective_completes_with_origin_and_blocks_switch(self):
        self.new_trip()
        self.setup_agreed(code="succ-wait", effective_offset=3600)
        self.consent(code="succ-wait", version=1)

        # 等待生效期间原机构合法起运并一路办完到达。
        self.assign(version=1)
        self.affirm("carrier-driver")
        ready = self.affirm("carrier-escort")
        self.clock.advance(300)
        started = self.open("ward-assister", ready["version"], "pickup", "wait-pickup")
        pickup = self.confirm("carrier-escort", started["ceremony"])
        self.assertEqual(pickup["to_employer"], "demo-carrier")
        arrived = self.open("carrier-escort", pickup["new_version"], "arrival", "wait-arrival")
        final = self.confirm("home-receiver", arrived["ceremony"])
        self.assertEqual(final["to_employer"], "demo-home")

        # 到达生效时点后新方不能接办这一趟。
        self.clock.advance(3300)
        state = self.inspect_trip("carrier-desk")
        self.assertEqual(state["stage"], "delivered")
        self.assertEqual(state["carrier"], "demo-carrier")
        self.fault("succession_trip_started", self.switch, state["version"], NEW_DESK,
                   "succ-wait")

        # 对账把条目终结为原方继续。
        reconciled = self.act(NEW_DESK, "reconcile-succession", {"agreement": "succ-wait"})
        self.assertEqual(reconciled["reconciled"], [{
            "agreement": "succ-wait", "trip": TRIP, "state": "origin_continued",
            "reason": "origin_completed_before_switch"}])
        view = self.act(NEW_AUDITOR, "view-succession", {"agreement": "succ-wait"})
        self.assertEqual(view["entries"][0]["state"], "origin_continued")
        self.assertIsNone(view["entries"][0]["switch"])

        # 历史回执按实际承运事实仍归原方，新方读不到。
        self.assertEqual([r["stage"] for r in self.finder("carrier-auditor")],
                         ["pickup", "arrival"])
        self.fault("not_found", self.act, NEW_AUDITOR, "list-receipts", {"trip": TRIP})
        self.fault("forbidden", self.appoint_new, state["version"])
        transferred = [row for row in self.all_audit("carrier-auditor")
                       if row["action"] == "custody_transferred"]
        self.assertEqual(len(transferred), 2)
        self.assertEqual(self.audit_subjects(NEW_AUDITOR, "custody_transferred"), [])
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_in_care_origin_patients_and_unlisted_bookings_are_outside_agreement(self):
        # 一趟已在原方照护中的患者行程，不纳入协议范围。
        self.new_trip("care-trip")
        self.assign("care-trip", "care-plan", version=1)
        self.affirm("carrier-driver", "care-trip", "care-plan")
        care_ready = self.affirm("carrier-escort", "care-trip", "care-plan")
        self.clock.advance(200)
        care_open = self.open("ward-assister", care_ready["version"], "pickup",
                              "care-pickup", trip="care-trip")
        care_pickup = self.confirm("carrier-escort", care_open["ceremony"])
        self.assertEqual(care_pickup["to_employer"], "demo-carrier")

        # 另一趟未起运预约进入有限协议范围。
        self.new_trip("handover-trip")
        self.setup_agreed(code="succ-only-handover", trips=("handover-trip",),
                          effective_offset=800)
        appointments = self.act(NEW_DESK, "list-succession-appointments", {
            "agreement": "succ-only-handover"})
        self.assertEqual([item["trip"] for item in appointments["items"]], ["handover-trip"])
        self.fault("not_found", self.inspect_trip, NEW_DESK, trip="care-trip")
        self.assertEqual([r["stage"] for r in self.finder("carrier-auditor", trip="care-trip")],
                         ["pickup"])
        self.assertEqual(self.audit_subjects(NEW_AUDITOR, "trip_requested"), [])
        # 原方调度清单同时包含在照护与待交接行程。
        work = self.act("carrier-desk", "list-trips", {"limit": 80})
        self.assertEqual({item["trip"] for item in work["items"]},
                         {"care-trip", "handover-trip"})
        self.assertTrue(self.gateway.inspect()["ok"])


class ConsentWithdrawal(SuccessionScenario):
    def test_withdraw_before_switch_stops_prep_and_origin_rearranges_own_resources(self):
        self.new_trip()
        self.setup_agreed(code="succ-pre-withdraw", effective_offset=3600)
        self.prep(code="succ-pre-withdraw", plan="prep-before-withdraw")
        self.consent(code="succ-pre-withdraw", version=1)

        withdrawn = self.withdraw_consent(
            1, code="succ-pre-withdraw", request_id="withdraw-pre-1")
        self.assertEqual(withdrawn["state"], "withdrawn")
        self.assertFalse(withdrawn["reverted"])
        # 同一请求编号重试找回同一结果。
        self.assertEqual(self.withdraw_consent(
            1, code="succ-pre-withdraw", request_id="withdraw-pre-1"), withdrawn)

        self.fault("succession_consent_withdrawn", self.switch, 1, NEW_DESK,
                   "succ-pre-withdraw")
        view = self.act(NEW_AUDITOR, "view-succession", {"agreement": "succ-pre-withdraw"})
        entry = view["entries"][0]
        self.assertEqual(entry["state"], "withdrawn")
        self.assertEqual(entry["preps"][0]["status"], "stopped")

        # 切换从未发生，原方预约仍在自己名下，可立即用原方资源重新派遣。
        redispatch = self.act("carrier-desk", "assign-crew", {
            "trip": TRIP, "version": 1, "plan": "plan-origin-after-withdraw",
            "driver": "carrier-driver", "escort": "carrier-escort", "vehicle": "demo-van"})
        self.assertEqual(redispatch["stage"], "assigned")
        projection = self.inspect_trip("ward-planner")
        self.assertEqual(projection["carrier"], "demo-carrier")
        self.assertEqual(projection["plan"]["code"], "plan-origin-after-withdraw")
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_withdraw_after_switch_reverts_identity_and_never_transfers_new_crew_to_origin(self):
        self.new_trip()
        self.setup_agreed(code="succ-revert", effective_offset=600)
        self.consent(code="succ-revert", version=1)
        self.clock.advance(600)  # 恰好生效

        switched = self.switch(1, code="succ-revert", request_id="switch-revert-1")
        self.assertEqual(switched["version"], 2)
        appointed = self.appoint_new(2, plan="new-plan-live")
        self.assertEqual(appointed["version"], 3)
        self.affirm(NEW_DRIVER, TRIP, "new-plan-live")
        ready = self.affirm(NEW_ESCORT, TRIP, "new-plan-live")
        self.assertEqual(ready["version"], 4)
        opened = self.open("ward-assister", ready["version"], "pickup", "north-pickup-live")

        current = self.inspect_trip("ward-planner")
        withdrawn = self.withdraw_consent(
            current["version"], code="succ-revert", reason="医院撤回本单认可",
            request_id="withdraw-after-switch")
        self.assertEqual(withdrawn["state"], "withdrawn")
        self.assertTrue(withdrawn["reverted"])
        self.assertEqual(withdrawn["closed_plan"], "new-plan-live")
        self.assertEqual(withdrawn["version"], 5)
        # 重试沿用请求编号，返回切换回退时的同一合法结果。
        self.assertEqual(self.withdraw_consent(
            current["version"], code="succ-revert", reason="医院撤回本单认可",
            request_id="withdraw-after-switch"), withdrawn)

        projection = self.inspect_trip("ward-planner")
        self.assertEqual(projection["carrier"], "demo-carrier")
        self.assertEqual(projection["stage"], "requested")
        self.assertNotIn("plan", projection)
        # 新方未完成的签认与交接全部停用。
        self.fault("ceremony_ended", self.confirm, NEW_ESCORT, opened["ceremony"])
        self.fault("no_plan", self.affirm, NEW_ESCORT, TRIP, "new-plan-live")

        # 原方用自己的备用班组重新安排，而不是接收新方确认过的人员车辆。
        reborn = self.act("carrier-desk", "assign-crew", {
            "trip": TRIP, "version": 5, "plan": "plan-origin-reborn",
            "driver": "backup-driver", "escort": "backup-escort", "vehicle": "alt-van"})
        self.assertEqual(reborn["version"], 6)
        self.fault("forbidden", self.act, "carrier-desk", "assign-crew", {
            "trip": TRIP, "version": 6, "plan": "plan-try-north",
            "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"})
        self.affirm("backup-driver", TRIP, "plan-origin-reborn")
        reborn_ready = self.affirm("backup-escort", TRIP, "plan-origin-reborn")
        pickup_open = self.open("ward-assister", reborn_ready["version"], "pickup",
                                "origin-reborn-pickup")
        pickup = self.confirm("backup-escort", pickup_open["ceremony"])
        self.assertEqual(pickup["to_employer"], "demo-carrier")
        self.assertEqual(pickup["second_worker"], "backup-escort")
        plan_view = self.inspect_trip("ward-planner")["plan"]
        self.assertEqual((plan_view["driver"], plan_view["escort"], plan_view["vehicle"]),
                         ("backup-driver", "backup-escort", "alt-van"))

        # 新方资源未被原方占用，仍可承接自己名下的其他预约。
        self.new_trip("north-own-trip", carrier=SUCCESSOR, patient_alias=OTHER)
        own = self.act(NEW_DESK, "assign-crew", {
            "trip": "north-own-trip", "version": 1, "plan": "north-own-plan",
            "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"})
        self.assertEqual(own["stage"], "assigned")

        view = self.act(NEW_AUDITOR, "view-succession", {"agreement": "succ-revert"})
        entry = view["entries"][0]
        self.assertEqual(entry["state"], "withdrawn")
        self.assertEqual(entry["switch"]["version"], 2)
        self.assertEqual(entry["withdrawal"]["reason"], "医院撤回本单认可")
        self.assertTrue(self.gateway.inspect()["ok"])


class SuccessionLifecycleExtra(SuccessionScenario):
    def test_reconsent_after_withdrawal_reconcile_scan_and_cross_org_denial(self):
        self.new_trip()
        self.setup_agreed(code="succ-cycle", effective_offset=3600)
        self.consent(code="succ-cycle", version=1)
        withdrawn = self.withdraw_consent(1, code="succ-cycle", request_id="withdraw-cycle")
        self.assertEqual(withdrawn["state"], "withdrawn")
        # 撤回后出发方可以用新的认可代次重新确认，历次事实仍在审计链中。
        renewed = self.consent(code="succ-cycle", version=1, request_id="reconsent-cycle")
        self.assertEqual(renewed["state"], "consented")
        self.assertEqual(renewed["generation"], 2)
        view = self.act(NEW_AUDITOR, "view-succession", {"agreement": "succ-cycle"})
        entry = view["entries"][0]
        self.assertEqual(entry["state"], "consented")
        self.assertEqual(entry["consent"]["generation"], 2)
        self.assertIsNotNone(entry["withdrawal"])
        # 原方审计员也能在预约概要中看到本协议条目。
        origin_appts = self.act("carrier-auditor", "list-succession-appointments", {})
        self.assertIn(TRIP, [item["trip"] for item in origin_appts["items"]])
        # 无待终结条目时的全量核对扫描。
        scan = self.act(NEW_DESK, "reconcile-succession", {})
        self.assertEqual(scan["checked_agreements"], 1)
        self.assertEqual(scan["reconciled"], [])
        # 非当事机构的调度员不能核对、非当事审计员不能查阅协议。
        self.fault("forbidden", self.act, "other-dispatcher", "reconcile-succession",
                   {"agreement": "succ-cycle"})
        self.fault("not_found", self.act, "other-auditor", "view-succession",
                   {"agreement": "succ-cycle"})
        self.assertTrue(self.gateway.inspect()["ok"])


class SuccessionHttpLoopback(SuccessionScenario):
    """经真实回环 HTTP + 设备证明走通承继全链，验证可办理接口的网络入口。"""

    def setUp(self):
        super().setUp()
        self.server = Server(0, self.gateway)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.port = self.server.server_port
        self.clients = {code: Client(self.port, badge) for code, badge in self.badges.items()}

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, who, action, request_id, body):
        return self.clients[who].execute(action, request_id, body)

    def test_http_full_chain_registration_certification_consent_switch_dispatch_departure_audit(self):
        code = "http-succ-trip"
        created = self.call("ward-planner", "request-trip", "http-create",
                            self.trip_document(code))
        effective_at = self.clock() + 300
        registered = self.call("carrier-desk", "register-succession", "http-register", {
            "code": "http-succ-agree", "origin": "demo-carrier", "successor": SUCCESSOR,
            "region": "demo-region", "effective_at": effective_at, "trips": [code]})
        self.assertEqual(registered["status"], "draft")
        self.call("carrier-desk", "certify-succession", "http-cert-origin",
                  {"agreement": "http-succ-agree"})
        self.call(NEW_DESK, "certify-succession", "http-cert-new",
                  {"agreement": "http-succ-agree"})
        consented = self.call("ward-planner", "consent-succession", "http-consent", {
            "agreement": "http-succ-agree", "trip": code, "version": created["version"]})
        self.assertFalse(consented["effective"])
        summaries = self.call(NEW_DESK, "list-succession-appointments", "http-list", {})
        self.assertNoAlias(summaries)
        self.call(NEW_DESK, "prepare-succession-crew", "http-prep", {
            "agreement": "http-succ-agree", "trip": code, "plan": "http-prep",
            "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"})

        self.clock.advance(300)
        switched = self.call(NEW_DESK, "switch-succession-trip", "http-switch", {
            "agreement": "http-succ-agree", "trip": code, "version": created["version"]})
        self.assertEqual(switched["carrier"], SUCCESSOR)
        appointed = self.call(NEW_DESK, "assign-crew", "http-assign", {
            "trip": code, "version": switched["version"], "plan": "http-new-plan",
            "driver": NEW_DRIVER, "escort": NEW_ESCORT, "vehicle": "north-van"})
        self.call(NEW_DRIVER, "acknowledge", "http-ack-driver",
                  {"trip": code, "plan": "http-new-plan"})
        ready = self.call(NEW_ESCORT, "acknowledge", "http-ack-escort",
                          {"trip": code, "plan": "http-new-plan"})
        self.assertEqual(ready["stage"], "ready")
        self.call("ward-assister", "open-custody", "http-open-pickup", {
            "trip": code, "version": ready["version"], "ceremony": "http-pickup",
            "kind": "pickup", "patient_alias": PATIENT})
        pickup = self.call(NEW_ESCORT, "confirm-custody", "http-confirm-pickup", {
            "ceremony": "http-pickup", "patient_alias": PATIENT})
        self.assertEqual(pickup["to_employer"], SUCCESSOR)
        self.call(NEW_ESCORT, "open-custody", "http-open-arrival", {
            "trip": code, "version": pickup["new_version"], "ceremony": "http-arrival",
            "kind": "arrival", "patient_alias": PATIENT})
        final = self.call("home-receiver", "confirm-custody", "http-confirm-arrival", {
            "ceremony": "http-arrival", "patient_alias": PATIENT})
        self.assertEqual(final["to_employer"], "demo-home")
        view = self.call("ward-planner", "view-trip", "http-view", {"trip": code})
        self.assertEqual(view["stage"], "delivered")
        audit = self.call(NEW_AUDITOR, "view-audit", "http-audit", {"limit": 80})
        actions = [row["action"] for row in audit["items"]]
        self.assertIn("succession_switched", actions)
        self.assertIn("custody_transferred", actions)
        self.assertTrue(self.gateway.inspect()["ok"])
