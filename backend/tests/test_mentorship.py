"""师承判定与受理凭据测试：覆盖同一 L1 下分支/授徒并发、撤回退办、原号找回和跨工坊独立办理。"""
from __future__ import annotations

import json
import sqlite3
import tempfile

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_ROWS
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    """每个测试前使用临时目录重置数据库，并清空受理凭据。"""
    tmpdir = tempfile.mkdtemp()
    db_path = f"{tmpdir}/test_workbench.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", db_path)

    from pathlib import Path
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p))
    db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
    db.executemany(
        "INSERT OR IGNORE INTO modules VALUES (?,?)",
        [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
    )
    db.commit()
    db.close()

    store.path = p
    store.active.set(None)
    store.__init__()
    yield


BRANCH = {
    "师承关系": "青花第四代", "代际层数": "1", "入门年份": "2026",
    "parent_lineage_id": 1, "workshop_id": 1,
}
APPRENTICE = {
    "学员姓名": "测试学徒", "入门时间": "2026-01-01", "所学技艺": "青花勾线",
    "lineage_id": 1, "technique_id": 1,
}


def _branch_no() -> str:
    branch = client.post("/api/lineage", json={"values": BRANCH}).json()["entry"]
    return client.post(f"/api/lineage/{branch['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]


# ==================== 既有行为保持不变 ====================

def test_registration_behaviour_and_messages_unchanged():
    """登记分支与授徒的必填字段、错误文案、成功状态保持原样。"""
    missing = client.post("/api/lineage", json={"values": {"师承关系": "缺字段"}})
    assert missing.json()["ok"] is False
    assert missing.json()["message"].startswith("缺少必填字段：")

    parent_unconfirmed = client.post("/api/lineage", json={
        "values": {**BRANCH, "parent_lineage_id": 5},
    })
    assert parent_unconfirmed.json()["ok"] is False
    assert "尚未确认" in parent_unconfirmed.json()["message"]

    apprentice = client.post("/api/apprentice", json={
        "values": {**APPRENTICE, "lineage_id": 5},
    })
    assert apprentice.json()["ok"] is False
    assert "尚未确认" in apprentice.json()["message"]

    ok = client.post("/api/lineage", json={"values": BRANCH})
    assert ok.json()["ok"] is True
    assert ok.json()["entry"]["status"] == "草稿"
    assert ok.json()["entry"]["pending"] is True


# ==================== 共用师承判定 ====================

def test_lineage_and_apprentice_share_judgment_and_record_own_result():
    """两模块共用同一师承判定，各自在记录上留下本次判定结果。"""
    branch = client.post("/api/lineage", json={"values": BRANCH}).json()["entry"]
    assert branch["师承判定"]["结果"] == "accept"
    assert branch["师承判定"]["谱系ID"] == 1

    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    assert appr["师承判定"]["结果"] == "accept"
    assert appr["师承判定"]["工作台"] == "apprentice"
    # 授徒读的是所挂分脉节点本身的资格，与分支读父节点共用同一份判定。
    assert appr["师承判定"]["谱系ID"] == 1


def test_preview_reports_workshop_and_snapshot():
    """预看返回判定、来源工作台和快照指纹。"""
    lineage_preview = client.post("/api/mentorship/preview", json={
        "workbench": "lineage", "values": BRANCH,
    }).json()
    assert lineage_preview["eligible"] is True
    assert lineage_preview["workbench"] == "lineage"
    assert lineage_preview["workshop_id"] == 1
    assert lineage_preview["preview"]["指纹"]

    apprentice_preview = client.post("/api/mentorship/preview", json={
        "workbench": "apprentice", "values": APPRENTICE,
    }).json()
    assert apprentice_preview["eligible"] is True
    assert apprentice_preview["workbench"] == "apprentice"


def test_verify_credentials_reports_origin_workbench():
    """两张受理凭据分别来自哪个工作台可以被核对。"""
    branch_no = _branch_no()
    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    appr_no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]

    result = client.post("/api/mentorship/acceptances/verify", json={
        "lineage_acceptance_no": branch_no,
        "apprentice_acceptance_no": appr_no,
    }).json()
    assert result["ok"] is True
    assert result["origins"][branch_no] == "lineage"
    assert result["origins"][appr_no] == "apprentice"
    assert result["same_lineage"] is True
    assert result["same_workshop"] is True

    swapped = client.post("/api/mentorship/acceptances/verify", json={
        "lineage_acceptance_no": appr_no,
        "apprentice_acceptance_no": branch_no,
    }).json()
    assert swapped["ok"] is False
    assert "工作台" in swapped["message"]


# ==================== 同一阶段资格冲突 ====================

def test_withdrawn_parent_ends_accepted_branch_with_basis():
    """分支已受理后父节点被撤回：确认时结束待确认并给出退办依据。"""
    branch_no = _branch_no()
    assert client.post("/api/lineage/1/actions", json={"action": "撤回记录"}).json()["ok"] is True

    confirm = client.post("/api/mentorship/acceptances/confirm", json={
        "acceptance_no": branch_no, "workbench": "lineage",
    }).json()
    assert confirm["ok"] is False
    assert "退办依据" in confirm["message"]
    assert confirm["acceptance"]["状态"] == "已退办"

    found = client.get(f"/api/mentorship/acceptances/{branch_no}").json()
    assert found["acceptance"]["退办依据"]


def test_withdrawn_parent_blocks_apprentice_and_keeps_receipt():
    """授徒与撤回同阶段：被阻断时保留原受理编号，不产生第二份入门回执。"""
    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]
    count_before = len(store.acceptances())

    client.post("/api/lineage/1/actions", json={"action": "撤回记录"})
    blocked = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "登记学徒"})
    assert blocked.json()["ok"] is False
    assert "退办依据" in blocked.json()["message"]
    assert store.find("apprentice", appr["id"])["受理编号"] == no
    assert len(store.acceptances()) == count_before


def test_blocked_apprentice_retries_on_available_sub_branch_without_new_receipt():
    """授徒被阻断后可凭原受理改选同工坊可用分脉，重试不发第二份回执。"""
    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]

    client.post("/api/lineage/1/actions", json={"action": "撤回记录"})
    assert client.get(f"/api/mentorship/acceptances/{no}").json()["acceptance"]["状态"] == "待确认"

    # 分脉 4 仍已确认且同属工坊 1，可作为可用承接点。
    retried = client.post("/api/mentorship/acceptances/retry", json={
        "acceptance_no": no, "lineage_id": 4, "workbench": "apprentice",
    }).json()
    assert retried["ok"] is True
    assert retried["acceptance"]["受理编号"] == no
    assert retried["acceptance"]["重试次数"] == 1
    assert len([r for r in store.acceptances() if r["工作台"] == "apprentice"]) == 1

    done = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "登记学徒"})
    assert done.json()["ok"] is True
    assert done.json()["entry"]["status"] == "已确认"
    assert done.json()["entry"]["受理编号"] == no


def test_retry_without_explicit_branch_picks_sibling_under_same_workshop():
    """不指定分脉时按原受理自动重选同父节点下可用分脉。"""
    appr = client.post("/api/apprentice", json={"values": {
        **APPRENTICE, "lineage_id": 4,
    }}).json()["entry"]
    no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]

    retried = client.post("/api/mentorship/acceptances/retry", json={
        "acceptance_no": no, "workbench": "apprentice",
    }).json()
    assert retried["ok"] is True
    assert retried["acceptance"]["谱系ID"] in (1, 4)


# ==================== 原号找回与过时预看 ====================

def test_public_confirmed_acceptance_retrieved_by_original_number():
    """公开完成的有效关系可用原号找回，重复确认不重复生成回执。"""
    branch_no = _branch_no()
    first = client.post("/api/mentorship/acceptances/confirm", json={
        "acceptance_no": branch_no, "workbench": "lineage",
    }).json()
    assert first["ok"] is True

    found = client.get(f"/api/mentorship/acceptances/{branch_no}").json()
    assert found["acceptance"]["状态"] == "已确认"

    again = client.post("/api/mentorship/acceptances/confirm", json={
        "acceptance_no": branch_no, "workbench": "lineage",
    }).json()
    assert again["ok"] is True
    assert "原受理编号" in again["message"]


def test_stale_preview_cannot_create_new_mentorship_after_withdrawal():
    """撤回后不能凭过时的预看建立新的师承关系。"""
    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]

    # 撤回承载授徒记录的谱系 1，凭据已记录的资格快照失效。
    client.post("/api/lineage/1/actions", json={"action": "撤回记录"})
    stale = client.post("/api/mentorship/acceptances/confirm", json={
        "acceptance_no": no, "workbench": "apprentice",
    }).json()
    assert stale["ok"] is False
    assert "退办依据" in stale["message"]

    # 撤回后也不能依据旧凭据重新确认。
    closed = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "登记学徒"})
    assert closed.json()["ok"] is False


# ==================== 跨工坊独立办理 ====================

def test_other_workshop_keeps_branch_certification_independent():
    """跨工坊同名节点按实际关联 ID 区分，另一工坊可独立继续自己的分支认证。"""
    # 工坊 3 下有一条与工坊 1 同名的分支，实际 ID 为 99。
    with store.edit("lineage"):
        store.rows("lineage").append({
            "id": 99, "status": "已确认", "pending": False, "abnormal": False,
            "师承关系": "青花第四代", "代际层数": "1", "入门年份": "2026",
            "workshop_id": 3, "parent_lineage_id": 3, "root_node": False,
        })

    # 工坊 3 内部按 ID 认证自己的同名分支，不受工坊 1 影响。
    own = client.post("/api/lineage", json={"values": {
        "师承关系": "青花第四代", "代际层数": "1", "入门年份": "2026",
        "parent_lineage_id": 3, "workshop_id": 3,
    }})
    assert own.json()["ok"] is True
    certified = client.post(
        f"/api/lineage/{own.json()['entry']['id']}/actions", json={"action": "认证谱系"})
    assert certified.json()["ok"] is True

    # 工坊 1 的同名分支也独立受理、独立认证，两者按实际 ID 区分。
    first = client.post("/api/lineage", json={"values": BRANCH})
    assert first.json()["ok"] is True
    assert first.json()["entry"]["parent_lineage_id"] == 1
    assert first.json()["entry"]["id"] != 99
    assert client.post(
        f"/api/lineage/{first.json()['entry']['id']}/actions", json={"action": "认证谱系"}
    ).json()["ok"] is True

    # 同名节点各自保留自己的实际父节点与工坊 ID。
    assert store.find("lineage", 99)["workshop_id"] == 3
    assert store.find("lineage", first.json()["entry"]["id"])["workshop_id"] == 1


# ==================== 完整并发场景 ====================

def test_two_forms_same_l1_lost_receipt_then_withdraw():
    """同一 L1 的两个表单：分支提交后丢回执，撤回 L1 同时送授徒，再到各工作台按原号核对。"""
    branch = client.post("/api/lineage", json={"values": BRANCH}).json()["entry"]
    branch_no = client.post(f"/api/lineage/{branch['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]
    appr = client.post("/api/apprentice", json={"values": APPRENTICE}).json()["entry"]
    appr_no = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "提交确认"}).json()["entry"]["受理编号"]

    # 丢一次确认回复：按原号找回，状态仍是待确认。
    lost = client.get(f"/api/mentorship/acceptances/{branch_no}").json()
    assert lost["workbench"] == "lineage"
    assert lost["acceptance"]["状态"] == "待确认"

    # 撤回 L1，同时送出已准备的授徒登记。
    client.post("/api/lineage/1/actions", json={"action": "撤回记录"})
    appr_result = client.post(f"/api/apprentice/{appr['id']}/actions", json={"action": "登记学徒"}).json()
    assert appr_result["ok"] is False
    assert "退办依据" in appr_result["message"]

    # 撤回还没结束时，已受理的分支结束待确认并给出退办依据。
    branch_result = client.post(f"/api/lineage/{branch['id']}/actions", json={"action": "认证谱系"}).json()
    assert branch_result["ok"] is False
    assert "退办依据" in branch_result["message"]

    # 各工作台仍可按原号找回各自凭据，来源工作台可核对。
    verify = client.post("/api/mentorship/acceptances/verify", json={
        "lineage_acceptance_no": branch_no,
        "apprentice_acceptance_no": appr_no,
    }).json()
    assert verify["origins"][branch_no] == "lineage"
    assert verify["origins"][appr_no] == "apprentice"
