"""谱系脉络领域服务：认证谱系时校验关联工坊存在，子节点需关联父节点。

资格读法统一走 :mod:`app.services.mentorship` 的师承判定，本模块只负责把判定
结果记到自己的记录上，并保管本工作台的受理凭据。既有必填字段、错误文案与成功
状态保持不变。
"""
from __future__ import annotations

from typing import Any

from app.services import acceptance, mentorship
from app.services.base import BaseModuleService
from app.store import ACCEPTANCE_MODULE, store


class LineageService(BaseModuleService):
    MODULE = "lineage"
    ENTITY = "谱系节点"
    OPERATION_TERM = "认证谱系"
    ACTION_HOLD = None
    LIST_FIELDS = ["师承关系", "代际层数", "入门年份", "掌门人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["师承关系", "代际层数", "入门年份"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回", "已退办"]
    ACTION_RULES = {"认证谱系": "已确认", "提交确认": "待确认", "撤回记录": "已撤回", "退办记录": "已退办"}
    NEGATIVE_ACTIONS = ["撤回记录", "退办记录"]
    TERMINAL_STATUSES = {"已撤回", "已退办"}

    # ---------- 登记 ----------

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记分支：既有校验与文案不变，额外把师承判定和受理凭据一起入账。"""
        with store.edit(self.MODULE, ACCEPTANCE_MODULE):
            entry, missing = self._create_entry(values)
            if entry is None:
                return None, missing
            verdict = mentorship.judge_lineage_node(
                entry, stage=entry["status"], action="创建分支",
            )
            entry["师承判定"] = verdict.as_record()
            record, _ = acceptance.issue(
                module=self.MODULE, entry_id=entry["id"], verdict=verdict,
                snapshot=verdict.evidence | {
                    "parent_lineage_id": entry.get("parent_lineage_id"),
                    "workshop_id": entry.get("workshop_id"),
                },
            )
            entry["受理编号"] = record["受理编号"]
        return entry, []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 校验关联工坊是否存在
        workshop_id = values.get("workshop_id")
        if workshop_id is not None:
            w_id = int(workshop_id) if not isinstance(workshop_id, int) else workshop_id
            w = store.find("workshop", w_id)
            if w is None:
                return None, [f"关联工坊ID {workshop_id} 不存在"]
            if w.get("status") == "已撤回":
                return None, [f"关联工坊 {w.get('工坊名称', '')} 已被撤回，无法创建谱系"]
        # 校验父节点
        parent_id = values.get("parent_lineage_id")
        if parent_id is not None:
            p_id = int(parent_id) if not isinstance(parent_id, int) else parent_id
            parent = store.find("lineage", p_id)
            if parent is None:
                return None, [f"父谱系节点ID {parent_id} 不存在"]
            if parent.get("status") != "已确认":
                return None, [f"父谱系节点 {parent.get('师承关系', '')} 尚未确认"]
            # 跨工坊同名节点按实际关联 ID 承接：父节点一律按 ID 解析，名称不参与比对。
            if workshop_id is None:
                values["workshop_id"] = parent.get("workshop_id")
        entry, missing = super()._create_entry(values)
        if entry is not None:
            # 补记父子实际关联 ID，跨工坊同名节点也不会串线。
            entry["parent_lineage_id"] = self._as_int(values.get("parent_lineage_id"))
            entry["workshop_id"] = self._as_int(values.get("workshop_id"))
            entry["root_node"] = entry["parent_lineage_id"] is None
        return entry, missing

    @staticmethod
    def _as_int(value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    # ---------- 动作 ----------

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE, ACCEPTANCE_MODULE):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        # 提交确认：受理入账，等确认回执。
        if action == "提交确认":
            verdict = mentorship.judge_lineage_node(entry, stage="待确认", action="提交确认")
            entry["师承判定"] = verdict.as_record()
            if not verdict.ok:
                entry["退办依据"] = verdict.basis or verdict.message
                entry["pending"] = False
                entry["status"] = "已退办"
                entry["abnormal"] = True
                entry["受理结果"] = verdict.as_record()
                return None, verdict.basis or verdict.message
            record, reused = acceptance.issue(
                module=self.MODULE, entry_id=entry_id, verdict=verdict,
                snapshot=verdict.evidence | {
                    "parent_lineage_id": entry.get("parent_lineage_id"),
                    "workshop_id": entry.get("workshop_id"),
                },
                action="创建分支",
            )
            record["状态"] = acceptance.STATUS_PENDING
            record["阶段"] = "待确认"
            entry["受理编号"] = record["受理编号"]
            entry["受理结果"] = record["最近判定"]
            entry["退办依据"] = None
            entry["status"] = target
            entry["pending"] = True
            entry["abnormal"] = False
            suffix = "，沿用原受理编号" if reused else ""
            return entry, f"{self.ENTITY}已{action}{suffix}"

        # 认证谱系：凭原受理复核资格，资格已撤回则结束待确认并给出退办依据。
        if action == "认证谱系":
            no = entry.get("受理编号")
            record = acceptance.find(no) if no else None
            if record is None:
                verdict = mentorship.judge_lineage_node(entry, stage="已确认", action="认证谱系")
                record, _ = acceptance.issue(
                    module=self.MODULE, entry_id=entry_id, verdict=verdict,
                    snapshot=verdict.evidence | {
                        "parent_lineage_id": entry.get("parent_lineage_id"),
                        "workshop_id": entry.get("workshop_id"),
                    },
                )
                entry["受理编号"] = record["受理编号"]
            else:
                verdict = mentorship.judge_acceptance(record, stage="已确认", action="认证谱系")
                if record.get("状态") in (acceptance.STATUS_WITHDRAWN, acceptance.STATUS_RETURNED):
                    verdict.result = mentorship.STALE
                    verdict.code = "acceptance_closed"
                    verdict.basis = (
                        f"受理编号 {record['受理编号']} 已{record.get('状态')}，"
                        f"不能凭过时的预看建立新的师承关系"
                    )
                    verdict.message = verdict.basis
            entry["师承判定"] = verdict.as_record()
            if not verdict.ok:
                basis = verdict.basis or verdict.message
                record["状态"] = acceptance.STATUS_RETURNED
                record["退办依据"] = basis
                record["最近判定"] = verdict.as_record()
                record["退办次数"] = int(record.get("退办次数", 0)) + 1
                record.setdefault("记录", []).append(
                    {"状态": acceptance.STATUS_RETURNED, "时间": verdict.checked_at, "说明": basis}
                )
                entry["退办依据"] = basis
                entry["受理结果"] = verdict.as_record()
                entry["status"] = "已退办"
                entry["pending"] = False
                entry["abnormal"] = True
                return None, f"{self.ENTITY} {entry_id} 已结束待确认并退办，退办依据：{basis}"
            # 资质撤回还没结束但已受理：沿用原受理继续。
            record["状态"] = acceptance.STATUS_CONFIRMED
            record["最近判定"] = verdict.as_record()
            record.setdefault("记录", []).append(
                {"状态": acceptance.STATUS_CONFIRMED, "时间": verdict.checked_at, "说明": verdict.message}
            )
            entry["受理结果"] = verdict.as_record()
            entry["退办依据"] = None

        # 撤回谱系时检查是否有学徒关联
        if action == "撤回记录":
            ref_apprentices = store.cross_ref("apprentice", "lineage_id", entry_id)
            if ref_apprentices:
                confirmed_apprentices = [a for a in ref_apprentices if a.get("status") == "已确认"]
                if confirmed_apprentices:
                    return None, f"谱系节点 {entry_id} 下有已确认学徒 {confirmed_apprentices[0].get('学员姓名', '')} 等{len(confirmed_apprentices)}人，无法撤回"
            # 本节点尚未完成的受理随撤回一并失效，旧预看不能再建新师承。
            self._revoke_acceptances(entry_id, basis=f"谱系节点 {entry_id} 已撤回")

        entry["status"] = target
        entry["pending"] = target not in ({"已确认", self.STATUS_ORDER[-1]} | self.TERMINAL_STATUSES)
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "撤回记录":
            # 被撤回的历史关系可以原号找回，但不再占着待处理。
            entry["pending"] = False
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _revoke_acceptances(entry_id: int, *, basis: str) -> None:
        # 既有历史记录没有受理编号，撤回时按记录 ID 找到同一工作台的凭据一起失效。
        for record in acceptance.of_entry("lineage", entry_id):
            if record.get("状态") in (acceptance.STATUS_PENDING, acceptance.STATUS_CONFIRMED):
                record["状态"] = acceptance.STATUS_WITHDRAWN
                record["退办依据"] = basis
                record.setdefault("记录", []).append(
                    {"状态": acceptance.STATUS_WITHDRAWN, "说明": basis}
                )

    # ---------- 判定结果落盘 ----------

    def record_verdict(self, entry_id: int, verdict: mentorship.MentorshipVerdict) -> None:
        entry = store.find(self.MODULE, entry_id)
        if entry is not None:
            entry["师承判定"] = verdict.as_record()

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["workshop_linked"] = sum(1 for r in rows if r.get("workshop_id"))
        base["root_nodes"] = sum(1 for r in rows if r.get("root_node"))
        base["with_acceptance"] = sum(1 for r in rows if r.get("受理编号"))
        return base
