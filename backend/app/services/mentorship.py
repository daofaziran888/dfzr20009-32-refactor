"""师承判定：谱系脉络与授徒记录共用的「师承能否承接新关系」读法。

判定只认实际关联 ID 与状态，不按名称比对；同一事务里业务记录与受理凭据一起可见，
因此分支受理、撤回和授徒登记在同一阶段看到的是同一份资格结论。

判定结果分三类：
- ``accept``  承接关系成立，可继续受理/确认；
- ``blocked`` 关联谱系或工坊当前不具备承接资格，阻断本次动作；
- ``stale``   凭据本身齐全，但它记录的资格快照已被撤回/变更，不能继续沿用。

阻断与失效都带 ``basis``（退办依据），调用方原样回填到各自的判定结果字段。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.store import store

ACCEPT = "accept"
BLOCKED = "blocked"
STALE = "stale"

WORKBENCH_LINEAGE = "lineage"
WORKBENCH_APPRENTICE = "apprentice"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class MentorshipVerdict:
    """一次师承判定的完整结论，可被受理凭据原样保存。"""

    result: str
    code: str
    message: str
    workbench: str
    action: str
    lineage_id: int | None = None
    workshop_id: int | None = None
    stage: str = "待确认"
    basis: str = ""
    acceptance_no: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    checked_at: str | None = None

    def __post_init__(self) -> None:
        if self.checked_at is None:
            self.checked_at = now()

    @property
    def ok(self) -> bool:
        return self.result == ACCEPT

    def as_record(self) -> dict[str, Any]:
        """写入业务记录/受理凭据的判定结果字段。"""
        return {
            "结果": self.result,
            "代码": self.code,
            "工作台": self.workbench,
            "动作": self.action,
            "谱系ID": self.lineage_id,
            "工坊ID": self.workshop_id,
            "阶段": self.stage,
            "说明": self.message,
            "退办依据": self.basis or None,
            "受理编号": self.acceptance_no,
            "核对时间": self.checked_at,
        }


def _workshop(workshop_id: int | None) -> dict[str, Any] | None:
    return store.find("workshop", workshop_id) if workshop_id is not None else None


def _workshop_of_node(node: dict[str, Any] | None) -> int | None:
    """节点的实际关联工坊 ID；同名不同坊也不会串线。"""
    return node.get("workshop_id") if node else None


def judge_workshop(workshop_id: int | None, *, action: str = "") -> MentorshipVerdict | None:
    """关联工坊是否可作为承接方：存在且未撤回。未指定工坊时不作限制。"""
    if workshop_id is None:
        return None
    workshop = _workshop(workshop_id)
    if workshop is None:
        basis = f"关联工坊ID {workshop_id} 不存在"
        return MentorshipVerdict(
            BLOCKED, "workshop_missing", basis, WORKBENCH_LINEAGE, action,
            workshop_id=workshop_id, basis=basis,
        )
    if workshop.get("status") == "已撤回":
        basis = f"关联工坊 {workshop.get('工坊名称', '')} 已被撤回，无法承接新的师承关系"
        return MentorshipVerdict(
            BLOCKED, "workshop_withdrawn", basis, WORKBENCH_LINEAGE, action,
            workshop_id=workshop_id, basis=basis,
        )
    return None


def judge_parent(
    parent_id: int,
    *,
    workshop_id: int | None = None,
    technique_id: int | None = None,
    stage: str = "待确认",
    action: str = "创建分支",
    workbench: str = WORKBENCH_LINEAGE,
    acceptance_no: str | None = None,
    checked_at: str | None = None,
) -> MentorshipVerdict:
    """判定父节点下能否承接新关系：父节点已确认、工坊有效且与提交工坊一致。

    ``technique_id`` 仅供授徒工作台使用：同一父节点先承接分支还是先承接学徒，
    读的是同一份父节点/工坊资格。
    """
    parent = store.find("lineage", parent_id)
    if parent is None:
        basis = f"父谱系节点ID {parent_id} 不存在"
        return MentorshipVerdict(
            BLOCKED, "parent_missing", basis, workbench, action,
            workshop_id=workshop_id, stage=stage, basis=basis,
            acceptance_no=acceptance_no, checked_at=checked_at,
        )
    parent_workshop_id = _workshop_of_node(parent)
    if parent.get("status") != "已确认":
        basis = f"父谱系节点 {parent.get('师承关系', '')} 尚未确认"
        return MentorshipVerdict(
            BLOCKED, "parent_unconfirmed", basis, workbench, action,
            parent_id, parent_workshop_id, stage, basis,
            acceptance_no=acceptance_no, checked_at=checked_at,
        )
    withdrawn = judge_workshop(parent_workshop_id, action=action)
    if withdrawn is not None:
        withdrawn.workbench = workbench
        withdrawn.lineage_id = parent_id
        withdrawn.stage = stage
        withdrawn.acceptance_no = acceptance_no
        withdrawn.checked_at = checked_at or withdrawn.checked_at
        return withdrawn
    # 跨工坊同名节点按实际关联 ID 区分，不按名称合并；提交方工坊若与父节点不同，
    # 仍各自凭实际 ID 独立承接，不因同名或不同坊互相阻断。
    if technique_id is not None:
        technique_verdict = _judge_technique(
            technique_id, workbench, action, stage,
            parent_id, parent_workshop_id, acceptance_no, checked_at,
        )
        if technique_verdict is not None:
            return technique_verdict
    return MentorshipVerdict(
        ACCEPT, "branch_accepted" if workbench == WORKBENCH_LINEAGE else "apprentice_accepted",
        "父节点与工坊均具备承接新关系的资格",
        workbench, action, parent_id, parent_workshop_id, stage,
        "", acceptance_no, checked_at=checked_at,
    )


def _judge_technique(
    technique_id: int,
    workbench: str,
    action: str,
    stage: str,
    lineage_id: int | None,
    workshop_id: int | None,
    acceptance_no: str | None,
    checked_at: str | None,
) -> MentorshipVerdict | None:
    technique = store.find("technique", technique_id)
    if technique is None:
        basis = f"关联技艺ID {technique_id} 不存在"
        return MentorshipVerdict(
            BLOCKED, "technique_missing", basis, workbench, action,
            lineage_id, workshop_id, stage, basis, acceptance_no, checked_at=checked_at,
        )
    if technique.get("status") != "已确认":
        basis = f"关联技艺 {technique.get('工序名称', '')} 尚未确认，学徒须学习已确认技艺"
        return MentorshipVerdict(
            BLOCKED, "technique_unconfirmed", basis, workbench, action,
            lineage_id, workshop_id, stage, basis, acceptance_no, checked_at=checked_at,
        )
    return None


def judge_lineage_node(
    entry: dict[str, Any],
    *,
    stage: str | None = None,
    action: str = "创建分支",
    acceptance_no: str | None = None,
    checked_at: str | None = None,
) -> MentorshipVerdict:
    """判定一条谱系记录能否承接：有父节点看父节点，根节点只看所属工坊。

    判定父节点时只看父节点自身所属工坊，不与子节点工坊比对——历史迁移来的
    同名节点可能挂在不同工坊下，各自凭实际关联 ID 独立办理。
    """
    stage = stage or entry.get("status") or "待确认"
    parent_id = entry.get("parent_lineage_id")
    if parent_id is not None:
        verdict = judge_parent(
            int(parent_id), stage=stage, action=action,
            acceptance_no=acceptance_no, checked_at=checked_at,
        )
        verdict.lineage_id = int(parent_id)
        return verdict
    workshop_verdict = judge_workshop(entry.get("workshop_id"), action=action)
    if workshop_verdict is not None:
        workshop_verdict.lineage_id = entry.get("id")
        workshop_verdict.stage = stage
        workshop_verdict.acceptance_no = acceptance_no
        return workshop_verdict
    return MentorshipVerdict(
        ACCEPT, "root_accepted", "根节点所属工坊具备承接资格",
        WORKBENCH_LINEAGE, action, entry.get("id"), entry.get("workshop_id"), stage,
        "", acceptance_no, checked_at=checked_at,
    )


def judge_apprentice(
    *,
    lineage_id: int,
    technique_id: int | None = None,
    stage: str = "待确认",
    action: str = "登记学徒",
    acceptance_no: str | None = None,
    checked_at: str | None = None,
) -> MentorshipVerdict:
    """判定谱系节点下能否承接新学徒：节点已确认、所属工坊有效、技艺已确认。

    与分支判定共用同一套工坊/技艺资格读法；分支判定读父节点，授徒判定读所挂的
    分脉节点本身——两者在同一条师承链上互为上下游。
    """
    lineage = store.find("lineage", lineage_id)
    if lineage is None:
        basis = f"关联谱系ID {lineage_id} 不存在"
        return MentorshipVerdict(
            BLOCKED, "lineage_missing", basis, WORKBENCH_APPRENTICE, action,
            None, None, stage, basis, acceptance_no, checked_at=checked_at,
        )
    workshop_id = _workshop_of_node(lineage)
    if lineage.get("status") != "已确认":
        basis = f"关联谱系 {lineage.get('师承关系', '')} 尚未确认，学徒须在已确认谱系下登记"
        return MentorshipVerdict(
            BLOCKED, "lineage_unconfirmed", basis, WORKBENCH_APPRENTICE, action,
            lineage_id, workshop_id, stage, basis, acceptance_no, checked_at=checked_at,
        )
    workshop_verdict = judge_workshop(workshop_id, action=action)
    if workshop_verdict is not None:
        workshop_verdict.workbench = WORKBENCH_APPRENTICE
        workshop_verdict.lineage_id = lineage_id
        workshop_verdict.stage = stage
        workshop_verdict.acceptance_no = acceptance_no
        return workshop_verdict
    if technique_id is not None:
        technique_verdict = _judge_technique(
            technique_id, WORKBENCH_APPRENTICE, action, stage,
            lineage_id, workshop_id, acceptance_no, checked_at,
        )
        if technique_verdict is not None:
            return technique_verdict
    return MentorshipVerdict(
        ACCEPT, "apprentice_accepted", "谱系、工坊与技艺均具备承接新学徒的资格",
        WORKBENCH_APPRENTICE, action, lineage_id, workshop_id, stage,
        "", acceptance_no, checked_at=checked_at,
    )


def judge_acceptance(
    record: dict[str, Any],
    *,
    stage: str | None = None,
    action: str | None = None,
    checked_at: str | None = None,
) -> MentorshipVerdict:
    """复核一张既有受理凭据：资格撤回时给出退办依据，凭据仍有效时允许继续。"""
    workbench = record.get("工作台") or ""
    lineage_id = record.get("谱系ID")
    held_workshop_id = record.get("工坊ID")
    stage = stage or record.get("阶段") or "待确认"
    action = action or record.get("动作") or ""
    no = record.get("受理编号")

    if workbench == WORKBENCH_LINEAGE and lineage_id is not None:
        node = store.find(WORKBENCH_LINEAGE, record.get("记录ID"))
        if node is None:
            basis = f"谱系节点 {record.get('记录ID')} 已不存在或已归档"
            return MentorshipVerdict(
                BLOCKED, "lineage_missing", basis, workbench, action,
                lineage_id, held_workshop_id, stage, basis, no, checked_at=checked_at,
            )
        current = judge_lineage_node(
            node, stage=stage, action=action, acceptance_no=no, checked_at=checked_at,
        )
    elif workbench == WORKBENCH_APPRENTICE and lineage_id is not None:
        current = judge_apprentice(
            lineage_id=lineage_id, technique_id=record.get("技艺ID"), stage=stage,
            action=action, acceptance_no=no, checked_at=checked_at,
        )
    else:
        basis = "受理凭据缺少可核对的谱系或工作台"
        return MentorshipVerdict(
            BLOCKED, "acceptance_incomplete", basis, workbench, action,
            lineage_id, held_workshop_id, stage, basis, no, checked_at=checked_at,
        )

    if current.ok and held_workshop_id is not None and current.workshop_id != held_workshop_id:
        current.result = STALE
        current.code = "workshop_changed"
        current.basis = (
            f"受理凭据记录的工坊ID {held_workshop_id} 与当前关联工坊ID {current.workshop_id} 不一致"
        )
        current.message = current.basis
    elif current.result == BLOCKED:
        # 凭据本身齐全，但资格在受理之后被撤回：按失效凭据处理，供调用方结束待确认。
        current.result = STALE
        current.code = f"revoked:{current.code}"
    if action:
        current.action = action
    current.lineage_id = lineage_id
    current.workshop_id = held_workshop_id if held_workshop_id is not None else current.workshop_id
    current.acceptance_no = no
    current.stage = stage
    current.evidence["held_workshop_id"] = held_workshop_id
    return current


def same_workbench(records: list[dict[str, Any]]) -> bool:
    """多张凭据是否来自同一条工作台链；缺项或互相矛盾即不成立。"""
    benches = {record.get("工作台") for record in records}
    return len(benches) == 1 and None not in benches


def proforma(module: str, values: dict[str, Any]) -> tuple[MentorshipVerdict, dict[str, Any]]:
    """按待提交的登记值先算一份判定和快照，用于预看与受理入账。"""
    stage = "待确认"
    if module == WORKBENCH_LINEAGE:
        parent_id = values.get("parent_lineage_id")
        if parent_id is None:
            basis = "预看缺少父谱系节点，无法判定师承接资格"
            verdict = MentorshipVerdict(
                BLOCKED, "parent_missing", basis, module, "创建分支", stage=stage, basis=basis,
            )
        else:
            verdict = judge_parent(
                int(parent_id), workshop_id=_as_int(values.get("workshop_id")),
                stage=stage, action="创建分支",
            )
        snapshot = {
            "parent_lineage_id": _as_int(parent_id),
            "workshop_id": verdict.workshop_id or _as_int(values.get("workshop_id")),
            "parent_status": _status_of("lineage", _as_int(parent_id)),
            "workshop_status": _status_of("workshop", verdict.workshop_id),
        }
        return verdict, snapshot

    lineage_id = _as_int(values.get("lineage_id"))
    technique_id = _as_int(values.get("technique_id"))
    verdict = judge_apprentice(
        lineage_id=lineage_id or 0, technique_id=technique_id, stage=stage, action="登记学徒",
    )
    snapshot = {
        "lineage_id": lineage_id,
        "technique_id": technique_id,
        "workshop_id": verdict.workshop_id,
        "lineage_status": _status_of("lineage", lineage_id),
        "technique_status": _status_of("technique", technique_id),
        "workshop_status": _status_of("workshop", verdict.workshop_id),
    }
    return verdict, snapshot


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _status_of(module: str, entry_id: int | None) -> str | None:
    if entry_id is None:
        return None
    row = store.find(module, entry_id)
    return row.get("status") if row else None
