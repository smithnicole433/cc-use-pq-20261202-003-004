"""离线核对业务事实与审计链，定位需要复核的转运记录。"""

from . import ledger


def issue(kind, code):
    return {"kind": kind, "trip": code}


def check_plan(cx, trip):
    if trip["current_plan"] is None:
        if trip["stage"] in {"assigned", "ready", "in_care", "delivered"}:
            return issue("missing_plan", trip["code"])
        return None
    row = cx.execute("SELECT * FROM plans WHERE code=?", (trip["current_plan"],)).fetchone()
    if row is None or row["trip"] != trip["code"]:
        return issue("plan_ownership", trip["code"])
    if trip["stage"] in {"assigned", "ready", "in_care"} and row["closed_at"] is not None:
        return issue("premature_plan_release", trip["code"])
    if trip["stage"] in {"delivered", "canceled"} and row["closed_at"] is None:
        return issue("resource_leak", trip["code"])
    if trip["stage"] == "ready" and cx.execute(
        "SELECT count(*) FROM acknowledgments WHERE plan=?", (row["code"],),
    ).fetchone()[0] != 2:
        return issue("ready_without_two_actors", trip["code"])
    return None


def check_stage(cx, trip):
    facts = cx.execute(
        "SELECT * FROM custody_receipts WHERE trip=? ORDER BY seq",
        (trip["code"],),
    ).fetchall()
    count = {"in_care": 1, "delivered": 2}.get(trip["stage"], 0)
    if len(facts) != count:
        return issue("receipt_count", trip["code"])
    expected_org = trip["sender"]
    expected_worker = None
    version = 0
    for fact, expected in zip(facts, ("pickup", "arrival")):
        goal = trip["carrier"] if expected == "pickup" else trip["destination"]
        if (fact["stage"] != expected or fact["from_employer"] != expected_org
                or fact["to_employer"] != goal or fact["old_version"] < version
                or fact["new_version"] != fact["old_version"] + 1):
            return issue("custody_progression", trip["code"])
        if fact["new_version"] > trip["version"]:
            return issue("future_receipt", trip["code"])
        ceremony = cx.execute("SELECT * FROM ceremonies WHERE code=?", (fact["ceremony"],)).fetchone()
        if (not ceremony or ceremony["state"] != "completed" or ceremony["trip"] != trip["code"]
                or ceremony["plan"] != fact["plan"] or ceremony["trip_version"] != fact["old_version"]
                or ceremony["starter"] != fact["first_worker"] or ceremony["counterpart"] != fact["second_worker"]):
            return issue("receipt_stamp", trip["code"])
        expected_org, expected_worker = goal, fact["second_worker"]
        version = fact["new_version"]
    if expected_org != trip["custody_org"] or expected_worker != trip["custody_worker"]:
        return issue("custody_owner", trip["code"])
    return None


def check_succession(cx):
    """核对承继协议的双方证明、切换状态与承运身份是否始终一致。"""
    problems = []
    agreements = cx.execute("SELECT * FROM succession_agreements ORDER BY code").fetchall()
    for ag in agreements:
        certs = {
            row["side"]: row
            for row in cx.execute(
                "SELECT * FROM succession_certifications WHERE agreement=?", (ag["code"],),
            ).fetchall()
        }
        if ag["status"] == "agreed" and set(certs) != {"origin", "successor"}:
            problems.append({"kind": "succession_certification", "agreement": ag["code"]})
        for side in ("origin", "successor"):
            cert = certs.get(side)
            if cert is None:
                continue
            person = cx.execute("SELECT employer FROM workers WHERE code=?", (cert["worker"],)).fetchone()
            if person is None or person["employer"] != ag[side]:
                problems.append({
                    "kind": "succession_cert_identity", "agreement": ag["code"], "side": side,
                })
        for scope in cx.execute(
            "SELECT * FROM succession_scopes WHERE agreement=? ORDER BY trip", (ag["code"],),
        ).fetchall():
            trip = cx.execute("SELECT carrier,stage FROM trips WHERE code=?", (scope["trip"],)).fetchone()
            if trip is None:
                problems.append({"kind": "succession_scope_missing_trip",
                                 "agreement": ag["code"], "trip": scope["trip"]})
                continue
            if scope["state"] == "switched":
                if trip["carrier"] != scope["successor"]:
                    problems.append({"kind": "succession_switch_carrier",
                                     "agreement": ag["code"], "trip": scope["trip"]})
                event = cx.execute(
                    """SELECT 1 FROM events WHERE action='succession_switched'
                       AND subject=? AND trip=? LIMIT 1""",
                    (ag["code"], scope["trip"]),
                ).fetchone()
                if event is None:
                    problems.append({"kind": "succession_switch_event",
                                     "agreement": ag["code"], "trip": scope["trip"]})
            elif trip["carrier"] != scope["origin"]:
                # 除已切换条目外，承运身份必须仍按原方事实归属（含撤回退回）。
                problems.append({"kind": "succession_scope_carrier",
                                 "agreement": ag["code"], "trip": scope["trip"],
                                 "state": scope["state"]})
            for prep in cx.execute(
                "SELECT code,org FROM succession_preps WHERE agreement=? AND trip=?",
                (ag["code"], scope["trip"]),
            ).fetchall():
                if prep["org"] != ag["successor"]:
                    problems.append({"kind": "succession_prep_org",
                                     "agreement": ag["code"], "prep": prep["code"]})
    return problems


def inspect(cx):
    chain = ledger.inspect(cx)
    sqlite_result = cx.execute("PRAGMA integrity_check(1)").fetchone()[0]
    related = cx.execute("PRAGMA foreign_key_check").fetchone()
    counts = {
        table: cx.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("employers", "workers", "trips", "plans", "custody_receipts",
                       "succession_agreements", "succession_scopes", "succession_preps")
    }
    problems = []
    for trip in cx.execute("SELECT * FROM trips ORDER BY code"):
        for check in (check_plan, check_stage, check_receipt_evidence):
            result = check(cx, trip)
            if result is not None:
                problems.append(result)
            if len(problems) >= 40:
                break
        if len(problems) >= 40:
            break
    if len(problems) < 40:
        problems.extend(check_succession(cx))
    return {
        "ok": bool(chain["valid"] and sqlite_result == "ok" and related is None and not problems),
        "audit": chain, "sqlite_integrity": sqlite_result == "ok", "foreign_keys_valid": related is None,
        "counts": counts, "problems": problems,
    }


def check_receipt_evidence(cx, trip):
    for fact in cx.execute("SELECT * FROM custody_receipts WHERE trip=? ORDER BY seq", (trip["code"],)):
        plan = cx.execute("SELECT * FROM plans WHERE code=?", (fact["plan"],)).fetchone()
        if not plan or plan["trip"] != trip["code"]:
            return issue("receipt_without_plan", trip["code"])
        if fact["stage"] == "pickup" and fact["second_worker"] != plan["escort"]:
            return issue("pickup_recipient", trip["code"])
        if fact["stage"] == "arrival" and (
            fact["first_worker"] != plan["escort"] or fact["second_worker"] != trip["receiver"]
        ):
            return issue("arrival_principals", trip["code"])
        for side in ("first", "second"):
            person = fact[f"{side}_worker"]
            credential = cx.execute(
                "SELECT worker FROM worker_certificates WHERE code=?", (fact[f"{side}_certificate"],),
            ).fetchone()
            badge = cx.execute("SELECT worker FROM badges WHERE code=?", (fact[f"{side}_badge"],)).fetchone()
            if credential is None or badge is None or credential["worker"] != person or badge["worker"] != person:
                return issue("receipt_identity_mismatch", trip["code"])
        events = cx.execute(
            """SELECT actor,at FROM events WHERE trip=? AND subject=? AND action='custody_transferred'""",
            (trip["code"], fact["ceremony"]),
        ).fetchall()
        if len(events) != 1 or events[0]["actor"] != fact["second_worker"] or events[0]["at"] != fact["transferred_at"]:
            return issue("receipt_without_event", trip["code"])
    return None
