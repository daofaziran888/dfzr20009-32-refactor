"""受理凭据服务：谱系脉络与授徒记录共用的受理、预看、回执和退办。

一条受理凭据 = 一次「师承能否承接新关系」动作的入账结果，包含：
- 受理编号（原号，公开且可找回）；
- 来源工作台（lineage / apprentice）与记录 ID；
- 师承判定结果与退办依据；
- 预看快照指纹，撤回后凭旧预看不能再建立新关系。

幂等：同一工作台 + 同一记录 + 同一动作重复提交，返回原受理编号，不补发第二份回执。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.services import mentorship
from app.store import ACCEPTANCE_MODULE, store

# 凭据状态：待确认（已受理待回执）→ 已确认（有效）/ 已撤回 / 已退办。
STATUS_PENDING = "待确认"
STATUS_CONFIRMED = "已确认"
STATUS_WITHDRAWN = "已撤回"
STATUS_RETURNED = "已退办"

ACTION_TERM = {
    mentorship.WORKBENCH_LINEAGE: "创建分支",
    mentorship.WORKBENCH_APPRENTICE: "登记学徒",
}


def _serial() -> int:
    return max((int(row.get("序号", 0)) for row in store.acceptances()), default=0) + 1


def _number(module: str, serial: int) -> str:
    prefix = "MSTR-L" if module == mentorship.WORKBENCH_LINEAGE else "MSTR-A"
    return f"{prefix}-{serial:06d}"


def fingerprint(snapshot: dict[str, Any]) -> str:
    """预看指纹：只看承接方的实际关联 ID 与状态，名称变化不影响。"""
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _snapshot(verdict: mentorship.MentorshipVerdict, extra: dict[str, Any]) -> dict[str, Any]:
    """补上判定所依赖的关联状态；节点上的附属字段（如父节点/工坊）一律用实际 ID。"""
    data = dict(extra)
    if verdict.lineage_id is not None:
        data.setdefault("lineage_id", verdict.lineage_id)
    if verdict.workshop_id is not None:
        data.setdefault("workshop_id", verdict.workshop_id)
    return data


def _match(
    *,
    module: str,
    entry_id: int,
    action: str,
    technique_id: int | None = None,
    basis_entry_id: int | None = None,
    basis_lineage_id: int | None = None,
) -> dict[str, Any] | None:
    """同一工作台 + 同一记录 + 同一动作视为同一次受理，返回原凭据。

    授徒改选分脉后 ``basis_lineage_id`` / ``basis_entry_id`` 会与最初不同；
    归属仍以原受理编号（同一工作台与动作）为准，避免补发第二份回执。
    """
    for row in store.acceptances():
        if row.get("工作台") != module or row.get("动作") != action:
            continue
        if basis_entry_id is not None and row.get("记录ID") != basis_entry_id:
            continue
        if basis_lineage_id is not None and row.get("依据谱系ID") != basis_lineage_id:
            continue
        if technique_id is not None and row.get("技艺ID") != technique_id:
            continue
        if basis_entry_id is None and basis_lineage_id is None and row.get("记录ID") != entry_id:
            continue
        return row
    return None


def _with_aliases(record: dict[str, Any]) -> dict[str, Any]:
    """对外同时给出中文原号和英文键，方便各工作台按原号直接核对。"""
    record.setdefault("acceptance_no", record.get("受理编号"))
    record.setdefault("workbench", record.get("工作台"))
    record.setdefault("entry_id", record.get("记录ID"))
    record.setdefault("lineage_id", record.get("谱系ID"))
    record.setdefault("workshop_id", record.get("工坊ID"))
    return record


def issue(
    *,
    module: str,
    entry_id: int,
    verdict: mentorship.MentorshipVerdict,
    snapshot: dict[str, Any],
    action: str | None = None,
    basis_lineage_id: int | None = None,
) -> tuple[dict[str, Any], bool]:
    """为一次师承动作入账受理凭据；幂等命中时返回原凭据并标记 reused。

    ``basis_lineage_id`` 是授徒登记最初依据的谱系节点；改选分脉后仍能命中原受理。
    """
    action = action or ACTION_TERM[module]
    existing = _match(
        module=module,
        entry_id=entry_id,
        action=action,
        technique_id=snapshot.get("technique_id") if module == mentorship.WORKBENCH_APPRENTICE else None,
        basis_lineage_id=basis_lineage_id if module == mentorship.WORKBENCH_APPRENTICE else None,
    )
    if existing is not None:
        existing["最近判定"] = verdict.as_record()
        return _with_aliases(existing), True

    snapshot = _snapshot(verdict, snapshot)
    serial = _serial()
    record: dict[str, Any] = {
        "序号": serial,
        "受理编号": _number(module, serial),
        "工作台": module,
        "动作": action,
        "记录ID": entry_id,
        "谱系ID": verdict.lineage_id,
        "依据谱系ID": (
            basis_lineage_id if basis_lineage_id is not None else verdict.lineage_id
        ),
        "工坊ID": verdict.workshop_id,
        "技艺ID": snapshot.get("technique_id"),
        "状态": STATUS_PENDING,
        "阶段": verdict.stage,
        "受理结果": verdict.as_record(),
        "预看": {"指纹": fingerprint(snapshot), "快照": snapshot},
        "退办依据": verdict.basis or None,
        "重试次数": 0,
        "退办次数": 0,
        "记录": [
            {"状态": STATUS_PENDING, "时间": verdict.checked_at, "说明": verdict.message},
        ],
    }
    # 首次入账即留下最近判定，后续复核在原号上更新而不是补发新回执。
    record["最近判定"] = verdict.as_record()
    store.rows(ACCEPTANCE_MODULE).append(record)
    return _with_aliases(record), False


def precheck(module: str, values: dict[str, Any]) -> dict[str, Any]:
    """预看：不落业务记录，只算判定和快照指纹，供表单先看资格和受理号占位。"""
    verdict, snapshot = mentorship.proforma(module, values)
    return {
        "workbench": module,
        "eligible": verdict.ok,
        "result": verdict.result,
        "code": verdict.code,
        "message": verdict.message,
        "basis": verdict.basis or None,
        "lineage_id": verdict.lineage_id,
        "workshop_id": verdict.workshop_id,
        "verdict": verdict.as_record(),
        "preview": {"指纹": fingerprint(snapshot), "快照": snapshot},
    }


def accept_preview(payload: dict[str, Any], *, snapshot_hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """按预看结果受理：给出受理编号占位，同时把预看快照固化成凭据可复核的指纹。

    真正的业务记录仍由各模块的登记/提交动作落盘；这里只负责发号，保证「受理编号
    先到、确认回执后到」的顺序，并且同一预看重复受理只返回原号。
    """
    module = payload.get("workbench")
    verdict, snapshot = mentorship.proforma(module, payload.get("values") or {})
    if snapshot_hint:
        snapshot = snapshot | snapshot_hint
    with store.edit(ACCEPTANCE_MODULE):
        record, reused = issue(
            module=module,
            entry_id=int(payload["entry_id"]),
            verdict=verdict,
            snapshot=snapshot,
            action=payload.get("action") or ACTION_TERM[module],
        )
    return {
        "ok": verdict.ok,
        "message": (
            f"受理编号 {record['受理编号']} 已受理，确认回执待返回"
            if verdict.ok else verdict.basis or verdict.message
        ),
        "reused": reused,
        "acceptance": record,
        "verdict": verdict.as_record(),
    }


def find(no: str) -> dict[str, Any] | None:
    return next((row for row in store.acceptances() if row.get("受理编号") == no), None)


def handoff(no: str, *, branch_id: int | None = None, workbench: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """把受理凭据交接到实际承接分脉：原号不变，谱系 ID 换成节点自身的实际 ID。

    分支工作台把「父节点受理」落到新建分支上；授徒工作台把「原受理」改挂到
    被选中的分脉上。两条路径都不会补发第二份回执。
    """
    with store.edit(ACCEPTANCE_MODULE):
        record = find(no)
        if record is None:
            return None, f"受理编号 {no} 不存在"
        if workbench is not None and record.get("工作台") != workbench:
            return None, f"受理编号 {no} 不能在其他工作台交接"
        if branch_id is not None:
            node = store.find("lineage", branch_id)
            if node is None:
                return None, f"谱系节点 {branch_id} 不存在"
            verdict = mentorship.judge_lineage_node(
                node, stage="已确认", action=record.get("动作") or ACTION_TERM[record["工作台"]],
                acceptance_no=record["受理编号"],
            )
            record["谱系ID"] = int(node.get("parent_lineage_id") or branch_id)
            record["分支ID"] = branch_id
            record["工坊ID"] = verdict.workshop_id
        else:
            verdict = mentorship.judge_acceptance(record, action=record.get("动作"))
        record["最近判定"] = verdict.as_record()
        record.setdefault("记录", []).append(
            {
                "状态": record.get("状态"),
                "时间": verdict.checked_at,
                "说明": f"交接到谱系ID {record.get('谱系ID')}：{verdict.message}",
            }
        )
        return record, f"受理编号 {no} 已交接到分脉ID {record.get('谱系ID')}"


def of_entry(module: str, entry_id: int) -> list[dict[str, Any]]:
    return [
        row for row in store.acceptances()
        if row.get("工作台") == module and row.get("记录ID") == entry_id
    ]


def confirm(no: str, *, workbench: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """确认回执：凭原受理编号把受理推进为有效关系；撤回/退办后不再确认。"""
    with store.edit(ACCEPTANCE_MODULE):
        record = find(no)
        if record is None:
            return None, f"受理编号 {no} 不存在"
        if workbench is not None and record.get("工作台") != workbench:
            return None, (
                f"受理编号 {no} 来自{_name(record.get('工作台'))}工作台，"
                f"不能在{_name(workbench)}工作台确认"
            )
        if record.get("状态") == STATUS_CONFIRMED:
            # 公开完成的有效关系按原号找回，不重复生成回执。
            return record, "受理已确认，按原受理编号返回"
        if record.get("状态") in (STATUS_WITHDRAWN, STATUS_RETURNED):
            return None, (
                f"受理编号 {no} 已{record.get('状态')}，退办依据：{record.get('退办依据') or '资格已撤回'}"
            )
        verdict = mentorship.judge_acceptance(record, action=record.get("动作"))
        if not verdict.ok:
            record["状态"] = STATUS_RETURNED
            record["退办依据"] = verdict.basis or verdict.message
            record["最近判定"] = verdict.as_record()
            record["退办次数"] = int(record.get("退办次数", 0)) + 1
            record.setdefault("记录", []).append(
                {"状态": STATUS_RETURNED, "时间": verdict.checked_at, "说明": record["退办依据"]}
            )
            return record, f"受理编号 {no} 已退办，退办依据：{record['退办依据']}"
        record["状态"] = STATUS_CONFIRMED
        record["最近判定"] = verdict.as_record()
        record.setdefault("记录", []).append(
            {"状态": STATUS_CONFIRMED, "时间": verdict.checked_at, "说明": verdict.message}
        )
        return record, f"受理编号 {no} 已确认"


def return_pending(
    no: str,
    *,
    basis: str | None = None,
    action: str | None = None,
    allow_confirmed: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    """资格撤回时结束待确认：保留原号，记录退办依据，并给出可执行的后续动作。"""
    with store.edit(ACCEPTANCE_MODULE):
        record = find(no)
        if record is None:
            return None, f"受理编号 {no} 不存在"
        if record.get("状态") != STATUS_PENDING and not (
            allow_confirmed and record.get("状态") == STATUS_CONFIRMED
        ):
            return None, f"受理编号 {no} 当前状态为{record.get('状态')}，不能退办"
        verdict = mentorship.judge_acceptance(record, action=action or record.get("动作"))
        if verdict.ok and not allow_confirmed:
            record["最近判定"] = verdict.as_record()
            return record, f"受理编号 {no} 的承接资格仍然有效，无需退办"
        basis = basis or verdict.basis or verdict.message
        record["状态"] = STATUS_RETURNED
        record["退办依据"] = basis
        record["最近判定"] = verdict.as_record()
        record["退办次数"] = int(record.get("退办次数", 0)) + 1
        record.setdefault("记录", []).append(
            {"状态": STATUS_RETURNED, "时间": verdict.checked_at, "说明": basis}
        )
        return record, f"受理编号 {no} 已结束待确认并退办，退办依据：{basis}"


def retry(
    no: str,
    *,
    lineage_id: int | None = None,
    workbench: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """按原受理重选可用分脉：回执编号不变，只推进重试次数和最新判定。"""
    with store.edit(ACCEPTANCE_MODULE, "apprentice"):
        record = find(no)
        if record is None:
            return None, f"受理编号 {no} 不存在"
        if workbench is not None and record.get("工作台") != workbench:
            return None, f"受理编号 {no} 不能在其他工作台重试"
        if record.get("状态") == STATUS_CONFIRMED:
            record["最近判定"] = mentorship.judge_acceptance(record, action=record.get("动作")).as_record()
            return record, f"受理编号 {no} 已确认，按原受理编号返回"
        if record.get("状态") != STATUS_PENDING:
            return None, (
                f"受理编号 {no} 已{record.get('状态')}，不能重试；退办依据：{record.get('退办依据') or '资格已撤回'}"
            )

        original_lineage_id = record.get("谱系ID")
        original_entry_id = record.get("记录ID")
        candidates: list[int] = []
        if lineage_id is not None:
            candidates.append(int(lineage_id))
        elif record.get("工作台") == mentorship.WORKBENCH_APPRENTICE:
            candidates.extend(_sibling_lineages(original_lineage_id))
        elif original_lineage_id is not None:
            candidates.append(int(original_lineage_id))

        last_verdict: mentorship.MentorshipVerdict | None = None
        for candidate in candidates:
            if record.get("工作台") == mentorship.WORKBENCH_APPRENTICE:
                # 改选分脉要落到授徒档案自己的记录上：档案的 lineage_id 随原受理一起更新。
                entry = store.find("apprentice", original_entry_id)
                if entry is not None and entry.get("lineage_id") != candidate:
                    entry["lineage_id"] = candidate
                verdict = mentorship.judge_apprentice(
                    lineage_id=candidate,
                    technique_id=record.get("技艺ID"),
                    stage=record.get("阶段") or "待确认",
                    action=record.get("动作") or ACTION_TERM[record.get("工作台")],
                    acceptance_no=record["受理编号"],
                )
            else:
                verdict = mentorship.judge_parent(
                    candidate, stage=record.get("阶段") or "待确认",
                    action=record.get("动作") or ACTION_TERM[record.get("工作台")],
                    acceptance_no=record["受理编号"],
                )
            last_verdict = verdict
            if not verdict.ok:
                continue
            # 原号不变：受理编号仍是原号，只更新所承接的分脉与最新判定。
            record["谱系ID"] = candidate
            record["工坊ID"] = verdict.workshop_id
            record["最近判定"] = verdict.as_record()
            record["状态"] = STATUS_PENDING
            record["退办依据"] = None
            record["重试次数"] = int(record.get("重试次数", 0)) + 1
            if record.get("工作台") == mentorship.WORKBENCH_APPRENTICE:
                entry = store.find("apprentice", original_entry_id)
                if entry is not None:
                    entry["师承判定"] = verdict.as_record()
                    entry["退办依据"] = None
            record.setdefault("记录", []).append(
                {
                    "状态": STATUS_PENDING,
                    "时间": verdict.checked_at,
                    "说明": f"按原受理重选分脉ID {candidate}：{verdict.message}",
                }
            )
            return _with_aliases(record), f"受理编号 {no} 已按原受理重选分脉ID {candidate}"

        if last_verdict is not None:
            record["最近判定"] = last_verdict.as_record()
        reason = (last_verdict.basis or last_verdict.message) if last_verdict else (
            record.get("退办依据") or "师承资格未恢复"
        )
        return None, f"受理编号 {no} 没有可用分脉，退办依据：{reason}"


def _sibling_lineages(lineage_id: int | None) -> list[int]:
    """同父节点下其他可用分脉，按实际关联 ID 返回，供授徒被阻断时改选。"""
    if lineage_id is None:
        return []
    node = store.find("lineage", lineage_id)
    if node is None:
        return []
    parent_id = node.get("parent_lineage_id")
    if parent_id is None:
        return [lineage_id]
    siblings = [
        int(row["id"]) for row in store.rows("lineage")
        if row.get("parent_lineage_id") == parent_id
        and row.get("workshop_id") == node.get("workshop_id")
    ]
    siblings.sort(key=lambda i: (i != int(lineage_id), i))
    return siblings


def _name(module: str | None) -> str:
    return "谱系脉络" if module == mentorship.WORKBENCH_LINEAGE else "授徒记录" if module == mentorship.WORKBENCH_APPRENTICE else str(module)


def verify_credentials(
    lineage_no: str,
    apprentice_no: str,
) -> dict[str, Any]:
    """核对两张受理凭据分别来自哪个工作台，以及是否同属一条师承链。"""
    left = find(lineage_no)
    right = find(apprentice_no)
    problems: list[str] = []
    if left is None:
        problems.append(f"受理编号 {lineage_no} 不存在")
    if right is None:
        problems.append(f"受理编号 {apprentice_no} 不存在")
    origins = {
        lineage_no: left.get("工作台") if left else None,
        apprentice_no: right.get("工作台") if right else None,
    }
    if left is not None and left.get("工作台") != mentorship.WORKBENCH_LINEAGE:
        problems.append(f"受理编号 {lineage_no} 来自{_name(left.get('工作台'))}工作台，不是谱系脉络受理凭据")
    if right is not None and right.get("工作台") != mentorship.WORKBENCH_APPRENTICE:
        problems.append(f"受理编号 {apprentice_no} 来自{_name(right.get('工作台'))}工作台，不是授徒记录受理凭据")
    # 同属一条师承链：分支凭据承接父节点 L1，授徒凭据登记在 L1 本身或它下方的分脉。
    chain = _lineage_chain(right.get("谱系ID")) if right is not None else set()
    same_lineage = (
        left is not None and right is not None
        and left.get("谱系ID") is not None
        and left.get("谱系ID") in chain
    )
    same_workshop = (
        left is not None and right is not None
        and left.get("工坊ID") is not None
        and left.get("工坊ID") == right.get("工坊ID")
    )
    if left is not None and right is not None and not same_lineage:
        problems.append("两张受理凭据不指向同一条师承关系")
    return {
        "ok": not problems,
        "message": "两张受理凭据均来自各自工作台且指向同一条师承关系" if not problems else "；".join(problems),
        "origins": origins,
        "lineage_workshop": left.get("工坊ID") if left else None,
        "apprentice_workshop": right.get("工坊ID") if right else None,
        "same_lineage": same_lineage,
        "same_workshop": same_workshop,
        "问题": problems,
    }


def _lineage_chain(lineage_id: int | None) -> set[int]:
    """谱系节点自身及其所有祖先节点的实际 ID，用于核对两条凭据同链。"""
    chain: set[int] = set()
    current = lineage_id
    while current is not None and current not in chain:
        chain.add(int(current))
        node = store.find("lineage", current)
        current = node.get("parent_lineage_id") if node else None
    return chain
