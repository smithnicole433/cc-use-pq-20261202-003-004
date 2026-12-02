"""用合成名册在回环接口上演示有限承继协议的完整可办理链路。

流程覆盖：协议登记 → 双方调度负责人证明 → 出发方预约人逐单认可 →
生效前概要与独立班组准备 → 临界点拒绝/到达后切换 → 新方派遣与乘务确认 →
起运/到达双边签认 → 双方审计清单与离线完整性核对。
"""

from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
import time

from .client import Client
from .contract import Fault
from .credentials.files import decode_badge
from .database import Database
from .demonstration import roster
from .http_gateway import Server
from .service import Gateway

SUCCESSOR = "north-carrier"
AGREEMENT = "succ-demo-agreement"
TRIP = "succ-demo-trip"
PATIENT = "samplea097"


class MutableClock:
    def __init__(self):
        self.value = int(time.time())

    def __call__(self):
        return self.value

    def advance(self, delta):
        self.value += delta


def successor_roster(now):
    manifest = roster(now)
    manifest["employers"].append(
        {"code": SUCCESSOR, "label": "北辰承继中心", "kind": "carrier", "region": "demo-region"},
    )
    people = [
        ("carrier-auditor", "demo-carrier", "auditor"),
        ("north-desk", SUCCESSOR, "dispatcher"),
        ("north-driver", SUCCESSOR, "driver"),
        ("north-escort", SUCCESSOR, "escort"),
        ("north-auditor", SUCCESSOR, "auditor"),
    ]
    manifest["workers"].extend(
        {"code": code, "employer": employer, "role": role, "display": f"合成身份 {code}"}
        for code, employer, role in people
    )
    manifest["vehicles"].append({
        "code": "north-van", "carrier": SUCCESSOR, "label": "新方照护车",
        "capabilities": ["wheelchair", "stretcher", "lift"],
    })
    manifest["worker_certificates"].extend(
        {"code": "cert-" + code, "worker": code, "start": now - 3600,
         "finish": now + 30 * 86_400}
        for code, _, _ in people
    )
    manifest["vehicle_certificates"].append(
        {"code": "cert-north-van", "vehicle": "north-van", "start": now - 3600,
         "finish": now + 30 * 86_400},
    )
    return manifest


def play(clients, clock):
    now = clock()
    created = clients["ward-planner"].execute("request-trip", "demo-create", {
        "code": TRIP, "destination": "demo-home", "receiver": "home-receiver",
        "patient_alias": PATIENT, "carrier": "demo-carrier",
        "window_start": now, "window_end": now + 3600, "equipment": ["stretcher"],
    })
    effective_at = now + 600
    registered = clients["carrier-desk"].execute("register-succession", "demo-register", {
        "code": AGREEMENT, "origin": "demo-carrier", "successor": SUCCESSOR,
        "region": "demo-region", "effective_at": effective_at, "trips": [TRIP],
    })
    clients["carrier-desk"].execute("certify-succession", "demo-cert-origin",
                                    {"agreement": AGREEMENT})
    clients["north-desk"].execute("certify-succession", "demo-cert-new",
                                 {"agreement": AGREEMENT})
    consented = clients["ward-planner"].execute("consent-succession", "demo-consent", {
        "agreement": AGREEMENT, "trip": TRIP, "version": created["version"]})

    summaries = clients["north-desk"].execute("list-succession-appointments", "demo-summary", {})
    if any("patient_alias" in item for item in summaries["items"]):
        raise RuntimeError("新方在切换前不应看到患者代号")
    prepared = clients["north-desk"].execute("prepare-succession-crew", "demo-prep", {
        "agreement": AGREEMENT, "trip": TRIP, "plan": "demo-north-prep",
        "driver": "north-driver", "escort": "north-escort", "vehicle": "north-van"})

    try:
        clients["north-desk"].execute("switch-succession-trip", "demo-switch-early", {
            "agreement": AGREEMENT, "trip": TRIP, "version": created["version"]})
    except Fault as exc:
        early_switch_code = exc.code
    else:
        raise RuntimeError("协议生效前不应允许新身份切换")
    if early_switch_code != "succession_not_effective":
        raise RuntimeError(f"生效前切换拒绝码不符：{early_switch_code}")

    clock.advance(600)  # 到达生效时点（半开区间含起点）
    switched = clients["north-desk"].execute("switch-succession-trip", "demo-switch", {
        "agreement": AGREEMENT, "trip": TRIP, "version": created["version"]})
    assigned = clients["north-desk"].execute("assign-crew", "demo-assign", {
        "trip": TRIP, "version": switched["version"], "plan": "demo-north-plan",
        "driver": "north-driver", "escort": "north-escort", "vehicle": "north-van"})
    clients["north-driver"].execute("acknowledge", "demo-ack-driver",
                                   {"trip": TRIP, "plan": "demo-north-plan"})
    ready = clients["north-escort"].execute("acknowledge", "demo-ack-escort",
                                           {"trip": TRIP, "plan": "demo-north-plan"})
    clients["ward-assister"].execute("open-custody", "demo-open-pickup", {
        "trip": TRIP, "version": ready["version"], "ceremony": "demo-pickup",
        "kind": "pickup", "patient_alias": PATIENT})
    pickup = clients["north-escort"].execute("confirm-custody", "demo-confirm-pickup", {
        "ceremony": "demo-pickup", "patient_alias": PATIENT})
    clients["north-escort"].execute("open-custody", "demo-open-arrival", {
        "trip": TRIP, "version": pickup["new_version"], "ceremony": "demo-arrival",
        "kind": "arrival", "patient_alias": PATIENT})
    arrival = clients["home-receiver"].execute("confirm-custody", "demo-confirm-arrival", {
        "ceremony": "demo-arrival", "patient_alias": PATIENT})

    new_audit = clients["north-auditor"].execute("view-audit", "demo-audit-new", {"limit": 80})
    origin_audit = clients["carrier-auditor"].execute("view-audit", "demo-audit-origin",
                                                      {"limit": 80})
    new_actions = [row["action"] for row in new_audit["items"]]
    origin_actions = [row["action"] for row in origin_audit["items"]]
    return {
        "created_version": created["version"],
        "registered_status": registered["status"],
        "consent_state": consented["state"],
        "prep_status": prepared["status"],
        "early_switch_rejected": early_switch_code,
        "switch": {"state": switched["state"], "carrier": switched["carrier"],
                   "version": switched["version"]},
        "assignment_stage": assigned["stage"],
        "crew_stage_after_confirm": ready["stage"],
        "pickup_to_employer": pickup["to_employer"],
        "arrival_to_employer": arrival["to_employer"],
        "new_auditor_sees_switch": "succession_switched" in new_actions,
        "new_auditor_sees_trip_requested": "trip_requested" in new_actions,
        "origin_auditor_sees_switch": "succession_switched" in origin_actions,
        "origin_auditor_sees_new_plan_assignment":
            any(row["subject"] == "demo-north-plan" for row in origin_audit["items"]),
    }


def run():
    with TemporaryDirectory(prefix="transferdesk-succession-demo-") as location:
        database = Database(Path(location) / "succession-demo.sqlite3")
        database.initialize()
        clock = MutableClock()
        service = Gateway(database, secrets.token_bytes(32), clock)
        manifest = successor_roster(clock())
        service.import_roster(manifest)
        with Server(0, service) as server:
            thread = Thread(target=server.serve_forever,
                            kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                clients = {}
                for row in manifest["workers"]:
                    code = row["code"]
                    bundle = service.issue_badge(
                        {"code": "badge-" + code, "worker": code,
                         "valid_until": clock() + 7200})
                    clients[code] = Client(server.server_port, decode_badge(bundle))
                result = play(clients, clock)
                proof = service.inspect()
                result["integrity_ok"] = proof["ok"]
                if not proof["ok"]:
                    result["integrity_problems"] = proof["problems"]
                return result
            finally:
                server.shutdown()
                thread.join(timeout=3)
