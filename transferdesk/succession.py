"""有限承继协议：两家承运法人、明确预约范围、生效时点与逐单认可。

责任边界始终按实际办理事实落库：

* 协议只在原承运方 ``origin`` 与新承运方 ``successor`` 之间成立，范围是登记时
  明确列出的预约清单，并校验同一服务区；
* 双方调度负责人分别用本人设备证明后协议才成立；
* 清单内每一趟未起运行程，还要由出发医院的预约人单独认可；
* 到达生效时点且认可有效时，新方调度负责人显式切换该单承运身份，原派遣与
  待签认在同一事务内关闭并记录去向；
* 认可在起运前撤回时，若已经切换则把该单退回原承运方，新方未完成的签认与
  班组准备一律停用，但新方人员车辆绝不自动改派给原方；
* 等待期间原方已合法起运的行程继续由原方办完，承继条目终结为
  ``origin_continued``。

本模块的任何投影都不包含患者代号；历史可见性由事件受众和冻结回执按实际责任
事实决定。
"""

import json

from .contract import (
    TIME_LIMIT, clash, deny, identifier, integer, missing, obj, reject, text,
)
from .credentials import registry
from .evidence import ledger
from .transfers import dispatch, orders

MAX_SCOPE = 100
UNSTARTED = {"requested", "assigned", "ready"}
PARTY_ROLES = {"dispatcher", "auditor"}
SENDER_ROLES = {"planner", "auditor"}


# ---------------------------------------------------------------------------
# 读取与投影
# ---------------------------------------------------------------------------

def load_agreement(cx, code):
    row = cx.execute(
        "SELECT * FROM succession_agreements WHERE code=?",
        (identifier(code, "承继协议编号"),),
    ).fetchone()
    if row is None:
        missing()
    return row


def load_scope(cx, agreement, trip_code):
    row = cx.execute(
        "SELECT * FROM succession_scopes WHERE agreement=? AND trip=?",
        (agreement, identifier(trip_code, "预约编号")),
    ).fetchone()
    if row is None:
        missing()
    return row


def certification_rows(cx, agreement):
    return cx.execute(
        """SELECT side,worker,badge,certificate,person_epoch,certified_at
           FROM succession_certifications WHERE agreement=? ORDER BY side""",
        (agreement,),
    ).fetchall()


def prep_rows(cx, agreement, trip):
    return cx.execute(
        """SELECT code,dispatcher,org,driver,escort,vehicle,status,
                  window_start,window_end,issued_at,closed_at
           FROM succession_preps WHERE agreement=? AND trip=? ORDER BY issued_at,code""",
        (agreement, trip),
    ).fetchall()


def entry_view(cx, now, scope):
    """单条承继预约概要；刻意不含患者代号与指定接收人。"""
    trip = orders.fetch(cx, scope["trip"])
    item = {
        "agreement": scope["agreement"],
        "trip": scope["trip"],
        "sender": trip["sender"],
        "destination": trip["destination"],
        "origin": scope["origin"],
        "successor": scope["successor"],
        "region": scope["region"],
        "window_start": trip["window_start"],
        "window_end": trip["window_end"],
        "equipment": json.loads(trip["equipment"]),
        "stage": trip["stage"],
        "version": trip["version"],
        "current_carrier": trip["carrier"],
        "state": scope["state"],
        "effective": False,
        "consent": None,
        "withdrawal": None,
        "switch": None,
        "preps": [dict(row) for row in prep_rows(cx, scope["agreement"], scope["trip"])],
    }
    agreement = load_agreement(cx, scope["agreement"])
    item["effective"] = now >= agreement["effective_at"]
    item["effective_at"] = agreement["effective_at"]
    if scope["consented_at"] is not None:
        item["consent"] = {
            "worker": scope["consent_worker"],
            "badge": scope["consent_badge"],
            "certificate": scope["consent_certificate"],
            "person_epoch": scope["consent_epoch"],
            "generation": scope["consent_generation"],
            "at": scope["consented_at"],
            "version": scope["consent_version"],
        }
    if scope["withdrawn_at"] is not None:
        item["withdrawal"] = {
            "worker": scope["withdraw_worker"],
            "at": scope["withdrawn_at"],
            "reason": scope["withdraw_reason"],
        }
    if scope["switched_at"] is not None:
        item["switch"] = {
            "at": scope["switched_at"],
            "version": scope["switch_version"],
            "origin_plan_closed": scope["origin_plan_closed"],
        }
    return item


def agreement_summary(cx, now, ag):
    scopes = cx.execute(
        "SELECT state FROM succession_scopes WHERE agreement=?", (ag["code"],),
    ).fetchall()
    states = {}
    for row in scopes:
        states[row["state"]] = states.get(row["state"], 0) + 1
    sides = [row["side"] for row in certification_rows(cx, ag["code"])]
    return {
        "agreement": ag["code"],
        "origin": ag["origin"],
        "successor": ag["successor"],
        "region": ag["region"],
        "effective_at": ag["effective_at"],
        "effective": now >= ag["effective_at"],
        "status": ag["status"],
        "registered_by": ag["registered_by"],
        "registered_at": ag["registered_at"],
        "certified_sides": sides,
        "trip_count": len(scopes),
        "scope_states": states,
        "changed_at": ag["changed_at"],
    }


def agreement_view(cx, now, ag):
    result = agreement_summary(cx, now, ag)
    result["certifications"] = [dict(row) for row in certification_rows(cx, ag["code"])]
    scopes = cx.execute(
        "SELECT * FROM succession_scopes WHERE agreement=? ORDER BY trip", (ag["code"],),
    ).fetchall()
    result["entries"] = [entry_view(cx, now, row) for row in scopes]
    return result


def is_party(ag, identity):
    return identity.employer in (ag["origin"], ag["successor"])


def can_view_agreement(cx, identity, ag):
    """双边调度/审计，或范围内出发医院的预约人/审计员可查阅协议记录。"""
    if identity.role in PARTY_ROLES and is_party(ag, identity):
        return True
    if identity.role in SENDER_ROLES:
        found = cx.execute(
            """SELECT 1 FROM succession_scopes s JOIN trips t ON t.code=s.trip
               WHERE s.agreement=? AND t.sender=? LIMIT 1""",
            (ag["code"], identity.employer),
        ).fetchone()
        if found is not None:
            return True
    return False


def list_successions(cx, now, identity, data):
    obj(data, optional=("after", "limit"))
    limit = integer(data.get("limit", 30), "页长", low=1, high=80)
    after = identifier(data["after"], "游标") if "after" in data else ""
    if identity.role not in {"dispatcher", "auditor", "planner"}:
        return {"items": [], "next_after": None}
    rows = cx.execute(
        """SELECT DISTINCT a.* FROM succession_agreements a
           LEFT JOIN succession_scopes s ON s.agreement=a.code
           WHERE a.code>? AND (
                 a.origin=? OR a.successor=?
                 OR s.trip IN (SELECT code FROM trips WHERE sender=?)
               )
           ORDER BY a.code LIMIT ?""",
        (after, identity.employer, identity.employer, identity.employer, limit + 1),
    ).fetchall()
    items = [agreement_summary(cx, now, row) for row in rows[:limit]]
    return {"items": items, "next_after": items[-1]["agreement"] if len(rows) > limit else None}


def view_succession(cx, now, identity, data):
    obj(data, required=("agreement",))
    ag = load_agreement(cx, data["agreement"])
    if not can_view_agreement(cx, identity, ag):
        missing()
    return agreement_view(cx, now, ag)


def list_appointments(cx, now, identity, data):
    """新方在生效前查看需要自己确认/准备的预约概要（无患者代号）。"""
    obj(data, optional=("agreement", "after", "limit"))
    limit = integer(data.get("limit", 30), "页长", low=1, high=80)
    after = identifier(data["after"], "游标") if "after" in data else ""
    filter_sql, params = "", []
    if "agreement" in data:
        ag = load_agreement(cx, data["agreement"])
        if not can_view_agreement(cx, identity, ag):
            missing()
        filter_sql = "AND s.agreement=?"
        params.append(ag["code"])
    clauses, relation_args = [], []
    if identity.role == "dispatcher":
        clauses.append("(s.origin=? OR s.successor=?)")
        relation_args.extend((identity.employer, identity.employer))
    elif identity.role == "auditor":
        # 承运方审计按协议当事机构；医院审计按出发方事实。
        clauses.append("(s.origin=? OR s.successor=?)")
        relation_args.extend((identity.employer, identity.employer))
        clauses.append("t.sender=?")
        relation_args.append(identity.employer)
    elif identity.role == "planner":
        clauses.append("t.sender=?")
        relation_args.append(identity.employer)
    else:
        return {"items": [], "next_after": None}
    relation = "(" + " OR ".join(clauses) + ")"
    rows = cx.execute(
        f"""SELECT s.* FROM succession_scopes s JOIN trips t ON t.code=s.trip
            WHERE s.trip>? {filter_sql} AND {relation}
            ORDER BY s.trip LIMIT ?""",
        (after, *params, *relation_args, limit + 1),
    ).fetchall()
    items = [entry_view(cx, now, row) for row in rows[:limit]]
    return {"items": items, "next_after": items[-1]["trip"] if len(rows) > limit else None}


# ---------------------------------------------------------------------------
# 协议登记与双方身份证明
# ---------------------------------------------------------------------------

def _validate_scope_trips(cx, ag_code, origin, region, trip_codes):
    if not isinstance(trip_codes, list) or not 1 <= len(trip_codes) <= MAX_SCOPE:
        reject("invalid_scope", f"获准预约范围须为 1 至 {MAX_SCOPE} 个明确预约编号")
    codes = []
    for raw in trip_codes:
        code = identifier(raw, "预约编号")
        if code in codes:
            reject("invalid_scope", "获准范围中的预约编号不得重复")
        codes.append(code)
    loaded = []
    for code in codes:
        trip = orders.fetch(cx, code)
        if trip["carrier"] != origin["code"]:
            clash("succession_trip_carrier", f"预约 {code} 的承运方不是协议原机构")
        if trip["stage"] not in UNSTARTED:
            clash("succession_trip_not_open", f"预约 {code} 已起运或终结，不能纳入承继范围")
        sender = registry.find(cx, "employers", trip["sender"])
        destination = registry.find(cx, "employers", trip["destination"])
        if sender["region"] != region or destination["region"] != region:
            clash("succession_scope_region", f"预约 {code} 超出协议载明的服务区")
        overlap = cx.execute(
            """SELECT a.code FROM succession_scopes s
               JOIN succession_agreements a ON a.code=s.agreement
               WHERE s.trip=? AND s.state IN ('listed','consented','switched')
               LIMIT 1""",
            (code,),
        ).fetchone()
        if overlap is not None:
            clash("succession_scope_overlap",
                  f"预约 {code} 已在协议 {overlap['code']} 的有效范围内")
        loaded.append(trip)
    return codes, loaded


def register(cx, now, identity, data):
    obj(data, required=("code", "origin", "successor", "region", "effective_at", "trips"))
    if identity.role != "dispatcher":
        deny()
    code = identifier(data["code"], "承继协议编号")
    origin = registry.employer(cx, identifier(data["origin"], "原承运机构"), kinds={"carrier"})
    successor = registry.employer(
        cx, identifier(data["successor"], "新承运机构"), kinds={"carrier"},
    )
    region = identifier(data["region"], "服务区域")
    if origin["code"] == successor["code"]:
        clash("succession_parties", "承继双方须是不同的独立承运法人")
    if origin["region"] != region or successor["region"] != region:
        clash("succession_region", "两家承运机构须同处协议载明的同一服务区")
    if identity.employer not in (origin["code"], successor["code"]):
        deny("只有协议双方的调度负责人可以登记承继协议")
    effective_at = integer(data["effective_at"], "生效时点", low=now + 1, high=TIME_LIMIT)
    if cx.execute("SELECT 1 FROM succession_agreements WHERE code=?", (code,)).fetchone():
        clash("succession_exists", "承继协议编号已使用")
    codes, _trips = _validate_scope_trips(cx, code, origin, region, data["trips"])
    cx.execute(
        """INSERT INTO succession_agreements(code,origin,successor,region,effective_at,status,
                                             registered_by,registered_at,changed_at)
           VALUES(?,?,?,?,?, 'draft', ?,?,?)""",
        (code, origin["code"], successor["code"], region, effective_at,
         identity.worker, now, now),
    )
    for trip_code in codes:
        cx.execute(
            """INSERT INTO succession_scopes(agreement,trip,origin,successor,region,state,updated_at)
               VALUES(?,?,?,?,?, 'listed', ?)""",
            (code, trip_code, origin["code"], successor["code"], region, now),
        )
    ledger.append(
        cx, now, "succession_registered", identity.worker, code,
        audience=(origin["code"], successor["code"]),
        facts={"origin": origin["code"], "successor": successor["code"], "region": region,
               "effective_at": effective_at, "trips": codes},
    )
    return {"agreement": code, "status": "draft", "effective_at": effective_at, "trips": codes}


def certify(cx, now, identity, data):
    obj(data, required=("agreement",))
    if identity.role != "dispatcher":
        deny()
    ag = load_agreement(cx, data["agreement"])
    if identity.employer == ag["origin"]:
        side = "origin"
    elif identity.employer == ag["successor"]:
        side = "successor"
    else:
        deny("只有承继协议双方的调度负责人可以证明所属身份")
    existing = cx.execute(
        "SELECT 1 FROM succession_certifications WHERE agreement=? AND side=?",
        (ag["code"], side),
    ).fetchone()
    if existing is not None:
        clash("succession_already_certified", "本侧调度负责人已完成身份证明")
    cx.execute(
        """INSERT INTO succession_certifications(agreement,side,worker,badge,certificate,
                                                 person_epoch,certified_at)
           VALUES(?,?,?,?,?,?,?)""",
        (ag["code"], side, identity.worker, identity.badge, identity.certificate,
         identity.credential_epoch, now),
    )
    ledger.append(
        cx, now, "succession_certified", identity.worker, ag["code"],
        audience=(ag["origin"], ag["successor"]),
        facts={"side": side, "worker": identity.worker, "certificate": identity.certificate,
               "badge": identity.badge, "person_epoch": identity.credential_epoch},
    )
    sides = {row["side"] for row in certification_rows(cx, ag["code"])}
    status = "agreed" if sides == {"origin", "successor"} else "draft"
    if status == "agreed":
        cx.execute(
            "UPDATE succession_agreements SET status='agreed',changed_at=? WHERE code=?",
            (now, ag["code"]),
        )
        ledger.append(
            cx, now, "succession_agreed", identity.worker, ag["code"],
            audience=(ag["origin"], ag["successor"]),
            facts={"certified_sides": sorted(sides)},
        )
    return {"agreement": ag["code"], "status": status, "certified_sides": sorted(sides)}


# ---------------------------------------------------------------------------
# 出发方预约人的逐单认可与撤回
# ---------------------------------------------------------------------------

def consent(cx, now, identity, data):
    obj(data, required=("agreement", "trip", "version"))
    if identity.role != "planner":
        deny("只有出发机构的预约人可以逐单认可承继")
    ag = load_agreement(cx, data["agreement"])
    scope = load_scope(cx, ag["code"], data["trip"])
    trip = orders.fetch(cx, scope["trip"])
    if identity.employer != trip["sender"]:
        deny("只有该行程出发医院的预约人可以确认本单")
    orders.has_version(trip, data["version"])
    if ag["status"] != "agreed":
        clash("succession_not_agreed", "承继协议尚未由双方调度负责人确认")
    if scope["state"] not in {"listed", "withdrawn"}:
        if scope["state"] == "consented":
            clash("succession_consent_exists", "本单已有有效的出发方认可")
        if scope["state"] == "switched":
            clash("succession_already_switched", "该单已完成承继切换")
        clash("succession_consent_closed", f"该承继条目已终结（{scope['state']}）")
    if trip["carrier"] != ag["origin"]:
        clash("succession_carrier_mismatch", "预约当前承运方与协议原机构不一致")
    if trip["stage"] not in UNSTARTED:
        clash("succession_trip_started", "行程已经起运，不能再办理承继认可")
    generation = scope["consent_generation"] + 1
    cx.execute(
        """UPDATE succession_scopes
           SET state='consented',consent_worker=?,consent_badge=?,consent_certificate=?,
               consent_epoch=?,consent_generation=?,consented_at=?,consent_version=?,updated_at=?
           WHERE agreement=? AND trip=?""",
        (identity.worker, identity.badge, identity.certificate, identity.credential_epoch,
         generation, now, trip["version"], now, ag["code"], trip["code"]),
    )
    ledger.append(
        cx, now, "succession_trip_consented", identity.worker, ag["code"], trip=trip["code"],
        audience=(trip["sender"], ag["origin"], ag["successor"]),
        facts={"generation": generation, "version": trip["version"],
               "effective_at": ag["effective_at"], "effective": now >= ag["effective_at"]},
    )
    return {"agreement": ag["code"], "trip": trip["code"], "state": "consented",
            "generation": generation, "version": trip["version"],
            "effective_at": ag["effective_at"], "effective": now >= ag["effective_at"]}


def withdraw_consent(cx, now, identity, data):
    obj(data, required=("agreement", "trip", "version", "reason"))
    if identity.role != "planner":
        deny("只有出发机构的预约人可以撤回本单认可")
    reason = text(data["reason"], "撤回原因", 120)
    ag = load_agreement(cx, data["agreement"])
    scope = load_scope(cx, ag["code"], data["trip"])
    trip = orders.fetch(cx, scope["trip"])
    if identity.employer != trip["sender"]:
        deny("只有该行程出发医院的预约人可以撤回认可")
    orders.has_version(trip, data["version"])
    if scope["state"] not in {"consented", "switched"}:
        clash("succession_consent_inactive", "当前没有可撤回的本单认可")
    if trip["stage"] in {"in_care", "delivered"}:
        clash("succession_trip_started", "行程已经起运，认可不能撤回")

    reverted = scope["state"] == "switched"
    closed_plan = None
    new_version = trip["version"]
    if reverted:
        if trip["carrier"] != ag["successor"]:
            clash("succession_state_conflict", "切换后的承运身份与协议新方不一致")
        if trip["current_plan"]:
            current = dispatch.plan(cx, trip["current_plan"])
            if current["closed_at"] is None:
                closed_plan = current["code"]
                # 关闭新方未完成的派遣并作废其待签认，资源回到可重新安排状态。
                orders.close_assignment(cx, now, trip, "succession_consent_withdrawn")
        new_version = trip["version"] + 1
        cx.execute(
            """UPDATE trips SET carrier=?,stage='requested',current_plan=NULL,
                                 version=?,changed_at=? WHERE code=? AND version=?""",
            (ag["origin"], new_version, now, trip["code"], trip["version"]),
        )
    # 新方生效前准备的独立班组一并停用；它们从未成为原方派遣，不会自动改派。
    cx.execute(
        """UPDATE succession_preps SET status='stopped',closed_at=?
           WHERE agreement=? AND trip=? AND status='prepared'""",
        (now, ag["code"], trip["code"]),
    )
    cx.execute(
        """UPDATE succession_scopes SET state='withdrawn',withdrawn_at=?,withdraw_worker=?,
               withdraw_reason=?,updated_at=? WHERE agreement=? AND trip=?""",
        (now, identity.worker, reason, now, ag["code"], trip["code"]),
    )
    ledger.append(
        cx, now, "succession_consent_withdrawn", identity.worker, ag["code"], trip=trip["code"],
        audience=(trip["sender"], ag["origin"], ag["successor"]),
        facts={"reason": reason, "previous_state": scope["state"], "reverted": reverted,
               "closed_plan": closed_plan, "version": new_version},
    )
    return {"agreement": ag["code"], "trip": trip["code"], "state": "withdrawn",
            "reverted": reverted, "closed_plan": closed_plan, "version": new_version}


# ---------------------------------------------------------------------------
# 生效临界点的显式切换
# ---------------------------------------------------------------------------

def switch_trip(cx, now, identity, data):
    obj(data, required=("agreement", "trip", "version"))
    if identity.role != "dispatcher":
        deny("只有调度负责人可以办理承继切换")
    ag = load_agreement(cx, data["agreement"])
    if identity.employer != ag["successor"]:
        deny("只有承继新方的调度负责人可以接办该单切换")
    scope = load_scope(cx, ag["code"], data["trip"])
    trip = orders.fetch(cx, scope["trip"])
    orders.has_version(trip, data["version"])
    if ag["status"] != "agreed":
        clash("succession_not_agreed", "承继协议尚未由双方调度负责人确认")
    if scope["state"] == "listed":
        clash("succession_consent_required", "该预约尚未取得出发方预约人的单独认可")
    if scope["state"] == "withdrawn":
        clash("succession_consent_withdrawn", "出发方的本单认可已撤回，不能切换")
    if scope["state"] == "switched":
        clash("succession_already_switched", "该单已经切换到新承运身份")
    if scope["state"] in {"origin_continued", "canceled"}:
        clash("succession_trip_unavailable", "该承继条目已按实际办理事实终结")
    if now < ag["effective_at"]:
        clash("succession_not_effective",
              f"承继协议生效时点为 {ag['effective_at']}，此刻新身份尚不能派遣")
    if trip["carrier"] != ag["origin"]:
        clash("succession_carrier_mismatch", "预约当前承运方与协议原机构不一致")
    if trip["stage"] in {"in_care", "delivered"}:
        clash("succession_trip_started", "原机构已合法起运，该趟继续由原机构办完")
    if trip["stage"] == "canceled":
        clash("succession_trip_canceled", "预约已取消，不能切换")

    # 原派遣资源与待签认在同一事务内给出明确去向：关闭当前派遣、作废开放交接。
    origin_plan_closed = None
    if trip["current_plan"]:
        current = dispatch.plan(cx, trip["current_plan"])
        if current["closed_at"] is None:
            origin_plan_closed = current["code"]
            orders.close_assignment(cx, now, trip, "succession_handover")
    new_version = trip["version"] + 1
    cx.execute(
        """UPDATE trips SET carrier=?,current_plan=NULL,stage='requested',
                             version=?,changed_at=? WHERE code=? AND version=?""",
        (ag["successor"], new_version, now, trip["code"], trip["version"]),
    )
    cx.execute(
        """UPDATE succession_scopes SET state='switched',switched_at=?,switch_version=?,
               origin_plan_closed=?,updated_at=? WHERE agreement=? AND trip=?""",
        (now, new_version, origin_plan_closed, now, ag["code"], trip["code"]),
    )
    ledger.append(
        cx, now, "succession_switched", identity.worker, ag["code"], trip=trip["code"],
        audience=(trip["sender"], ag["origin"], ag["successor"]),
        facts={"version": new_version, "effective_at": ag["effective_at"],
               "consent_at": scope["consented_at"], "origin_plan_closed": origin_plan_closed},
    )
    return {"agreement": ag["code"], "trip": trip["code"], "state": "switched",
            "carrier": ag["successor"], "version": new_version,
            "effective_at": ag["effective_at"], "origin_plan_closed": origin_plan_closed}


# ---------------------------------------------------------------------------
# 生效前新方独立班组准备（不进入正式派遣，不占用原方计划）
# ---------------------------------------------------------------------------

def _prep_overlap(cx, prep_code, trip, driver, escort, vehicle):
    return cx.execute(
        """SELECT code FROM succession_preps
           WHERE status='prepared' AND code<>?
             AND (window_start<? AND window_end>?)
             AND (driver=? OR escort=? OR vehicle=?) LIMIT 1""",
        (prep_code, trip["window_end"], trip["window_start"], driver, escort, vehicle),
    ).fetchone()


def prepare_crew(cx, now, identity, data):
    obj(data, required=("agreement", "trip", "plan", "driver", "escort", "vehicle"))
    if identity.role != "dispatcher":
        deny("只有调度负责人可以准备承继班组")
    ag = load_agreement(cx, data["agreement"])
    if identity.employer != ag["successor"]:
        deny("只有承继新方的调度负责人可以准备独立班组")
    scope = load_scope(cx, ag["code"], data["trip"])
    if scope["state"] not in {"listed", "consented"}:
        clash("succession_scope_state", f"承继条目状态为 {scope['state']}，不能再准备班组")
    trip = orders.fetch(cx, scope["trip"])
    if trip["carrier"] != ag["origin"]:
        clash("succession_carrier_mismatch", "预约承运身份已经变化")
    plan_code = identifier(data["plan"], "准备班组编号")
    if cx.execute("SELECT 1 FROM succession_preps WHERE code=?", (plan_code,)).fetchone():
        clash("prep_exists", "班组准备编号已使用")
    driver = identifier(data["driver"], "司机编号")
    escort = identifier(data["escort"], "随车照护员编号")
    vehicle = identifier(data["vehicle"], "车辆编号")
    if driver == escort:
        deny("司机与随车照护员须为不同人员")
    at = max(now, trip["window_start"])
    stop = max(at + 1, trip["window_end"])
    driver_row, driver_cert = registry.operational_worker(cx, driver, "driver", at, stop)
    escort_row, escort_cert = registry.operational_worker(cx, escort, "escort", at, stop)
    if driver_row["employer"] != ag["successor"] or escort_row["employer"] != ag["successor"]:
        deny("准备班组必须全部使用新方自有人员，不得借用原机构身份")
    vehicle_row, vehicle_cert = registry.operational_vehicle(
        cx, vehicle, ag["successor"], at, stop, json.loads(trip["equipment"]),
    )
    # 与正式派遣一样遵守资源独占：既有开放计划和其他准备班组都不可重叠。
    if dispatch.overlaps(cx, trip, driver, escort, vehicle):
        clash("resource_reserved", "所选人员或车辆已有重叠派遣或正在照护")
    if _prep_overlap(cx, plan_code, trip, driver, escort, vehicle):
        clash("resource_reserved", "所选人员或车辆已在另一个承继准备班组中")
    cx.execute(
        """INSERT INTO succession_preps(code,agreement,trip,dispatcher,org,driver,
                driver_certificate,driver_epoch,escort,escort_certificate,escort_epoch,
                vehicle,vehicle_certificate,vehicle_epoch,window_start,window_end,issued_at,status)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'prepared')""",
        (plan_code, ag["code"], trip["code"], identity.worker, ag["successor"],
         driver_row["code"], driver_cert["code"], driver_row["epoch"],
         escort_row["code"], escort_cert["code"], escort_row["epoch"],
         vehicle_row["code"], vehicle_cert["code"], vehicle_row["epoch"],
         trip["window_start"], trip["window_end"], now),
    )
    ledger.append(
        cx, now, "succession_crew_prepared", identity.worker, plan_code, trip=trip["code"],
        audience=(ag["origin"], ag["successor"]),
        facts={"agreement": ag["code"], "driver": driver, "escort": escort, "vehicle": vehicle,
               "driver_certificate": driver_cert["code"], "escort_certificate": escort_cert["code"],
               "vehicle_certificate": vehicle_cert["code"]},
    )
    return {"prep": plan_code, "agreement": ag["code"], "trip": trip["code"],
            "status": "prepared", "driver": driver, "escort": escort, "vehicle": vehicle,
            "window_start": trip["window_start"], "window_end": trip["window_end"]}


# ---------------------------------------------------------------------------
# 对账：把等待期间已按原方事实起运/取消的条目终结
# ---------------------------------------------------------------------------

def reconcile(cx, now, identity, data):
    obj(data, optional=("agreement",))
    if identity.role != "dispatcher":
        deny("只有调度负责人可以核对承继条目去向")
    if "agreement" in data:
        ag = load_agreement(cx, data["agreement"])
        if identity.employer not in (ag["origin"], ag["successor"]):
            deny("只有协议双方的调度负责人可以核对该协议")
        agreements = [ag]
    else:
        agreements = cx.execute(
            "SELECT * FROM succession_agreements WHERE origin=? OR successor=?",
            (identity.employer, identity.employer),
        ).fetchall()
    reconciled = []
    for ag in agreements:
        scopes = cx.execute(
            "SELECT * FROM succession_scopes WHERE agreement=? AND state IN ('listed','consented')",
            (ag["code"],),
        ).fetchall()
        for scope in scopes:
            trip = orders.fetch(cx, scope["trip"])
            new_state = None
            reason = None
            if trip["stage"] in {"in_care", "delivered"} and trip["carrier"] == ag["origin"]:
                new_state = "origin_continued"
                reason = ("origin_departed_during_waiting" if trip["stage"] == "in_care"
                          else "origin_completed_before_switch")
            elif trip["stage"] == "canceled":
                new_state = "canceled"
                reason = "trip_canceled"
            if new_state is None:
                continue
            cx.execute(
                "UPDATE succession_scopes SET state=?,updated_at=? WHERE agreement=? AND trip=?",
                (new_state, now, ag["code"], scope["trip"]),
            )
            ledger.append(
                cx, now, "succession_entry_closed", identity.worker, ag["code"], trip=scope["trip"],
                audience=(trip["sender"], ag["origin"], ag["successor"]),
                facts={"state": new_state, "reason": reason,
                       "stage": trip["stage"], "carrier": trip["carrier"]},
            )
            reconciled.append({"agreement": ag["code"], "trip": scope["trip"],
                               "state": new_state, "reason": reason})
    return {"checked_agreements": len(agreements), "reconciled": reconciled}
