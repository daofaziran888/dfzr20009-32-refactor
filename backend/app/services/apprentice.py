"""授徒记录领域服务：学徒须关联谱系和技艺，考核通过后联动更新学徒状态。

资格读法与谱系脉络共用 :mod:`app.services.mentorship` 的师承判定；本模块把本次
判定的结果记到授徒档案上，并保管授徒工作台的受理凭据。既有必填字段、错误文案与
成功状态保持不变。
"""
from __future__ import annotations

from typing import Any

from app.services import acceptance, mentorship
from app.services.base import BaseModuleService
from app.store import ACCEPTANCE_MODULE, store


class ApprenticeService(BaseModuleService):
    MODULE = "apprentice"
    ENTITY = "授徒档案"
    OPERATION_TERM = "登记学徒"
    ACTION_HOLD = None
    LIST_FIELDS = ["学员姓名", "入门时间", "所学技艺", "指导师傅", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["学员姓名", "入门时间", "所学技艺"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回", "已退办"]
    ACTION_RULES = {"登记学徒": "已确认", "提交确认": "待确认", "撤回记录": "已撤回", "退办记录": "已退办"}
    NEGATIVE_ACTIONS = ["撤回记录", "退办记录"]
    TERMINAL_STATUSES = {"已撤回", "已退办"}

    # ---------- 登记 ----------

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记授徒：既有校验与文案不变，额外记录师承判定和受理凭据。"""
        with store.edit(self.MODULE, ACCEPTANCE_MODULE):
            entry, missing = self._create_entry(values)
            if entry is None:
                return None, missing
            verdict = mentorship.judge_apprentice(
                lineage_id=entry.get("lineage_id") or 0,
                technique_id=entry.get("technique_id"),
                stage=entry["status"], action="登记学徒",
            )
            entry["师承判定"] = verdict.as_record()
            record, _ = acceptance.issue(
                module=self.MODULE, entry_id=entry["id"], verdict=verdict,
                snapshot=verdict.evidence | {
                    "lineage_id": entry.get("lineage_id"),
                    "technique_id": entry.get("technique_id"),
                    "workshop_id": verdict.workshop_id,
                },
            )
            entry["受理编号"] = record["受理编号"]
            if (prior := acceptance.find(entry["受理编号"])) is not None:
                # 改选分脉后再次登记：原受理号不变，承接分脉更新到本次判定上。
                prior["谱系ID"] = verdict.lineage_id
                prior["工坊ID"] = verdict.workshop_id
                prior["最近判定"] = verdict.as_record()
        return entry, []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 校验关联谱系必须存在且已确认
        lineage_id = values.get("lineage_id")
        if lineage_id is not None:
            lid = int(lineage_id) if not isinstance(lineage_id, int) else lineage_id
            lineage = store.find("lineage", lid)
            if lineage is None:
                return None, [f"关联谱系ID {lineage_id} 不存在"]
            if lineage.get("status") != "已确认":
                return None, [f"关联谱系 {lineage.get('师承关系', '')} 尚未确认，学徒须在已确认谱系下登记"]
            # 判定统一走师承判定；经典错误文案保持不变。
            verdict = mentorship.judge_apprentice(
                lineage_id=lid,
                technique_id=self._as_int(values.get("technique_id")),
                stage="草稿", action="登记学徒",
            )
            if not verdict.ok and verdict.code in ("workshop_withdrawn", "workshop_missing"):
                return None, [verdict.message]

        # 校验关联技艺必须存在且已确认
        technique_id = values.get("technique_id")
        if technique_id is not None:
            tid = int(technique_id) if not isinstance(technique_id, int) else technique_id
            technique = store.find("technique", tid)
            if technique is None:
                return None, [f"关联技艺ID {technique_id} 不存在"]
            if technique.get("status") != "已确认":
                return None, [f"关联技艺 {technique.get('工序名称', '')} 尚未确认，学徒须学习已确认技艺"]

        entry, missing = super()._create_entry(values)
        if entry is not None:
            # 只认实际关联 ID；同名谱系节点不会互相顶替。
            entry["lineage_id"] = self._as_int(values.get("lineage_id"))
            entry["technique_id"] = self._as_int(values.get("technique_id"))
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
            result = self._run_action(entry_id, action)
            if result[0] is None:
                return result
        # 只有真正执行了撤回，才联动撤回关联考核和评级。
        if action == "撤回记录":
            with store.edit("assessment"):
                assessments = store.cross_ref("assessment", "apprentice_id", entry_id)
                for assess in assessments:
                    if assess.get("status") == "已确认":
                        assess["status"] = "已撤回"
                        assess["pending"] = False
                        assess["abnormal"] = True
            with store.edit("review"):
                reviews = store.cross_ref("review", "apprentice_id", entry_id)
                for rev in reviews:
                    if rev.get("status") == "已确认":
                        rev["status"] = "已撤回"
                        rev["pending"] = False
                        rev["abnormal"] = True
        return result

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        # 提交确认：受理入账，等确认回执。
        if action == "提交确认":
            verdict = mentorship.judge_apprentice(
                lineage_id=entry.get("lineage_id") or 0,
                technique_id=entry.get("technique_id"),
                stage="待确认", action="提交确认",
            )
            entry["师承判定"] = verdict.as_record()
            if not verdict.ok:
                entry["退办依据"] = verdict.basis or verdict.message
                entry["status"] = "已退办"
                entry["pending"] = False
                entry["abnormal"] = True
                entry["受理结果"] = verdict.as_record()
                return None, verdict.basis or verdict.message
            prior = acceptance.find(entry.get("受理编号")) if entry.get("受理编号") else None
            record, reused = acceptance.issue(
                module=self.MODULE, entry_id=entry_id, verdict=verdict,
                snapshot=verdict.evidence | {
                    "lineage_id": entry.get("lineage_id"),
                    "technique_id": entry.get("technique_id"),
                    "workshop_id": verdict.workshop_id,
                },
                action="登记学徒",
                basis_lineage_id=(prior or {}).get("依据谱系ID") or entry.get("lineage_id"),
            )
            if reused and verdict.lineage_id is not None and record.get("谱系ID") != verdict.lineage_id:
                # 改选分脉后再次提交，原号不变，承接分脉更新到本次判定上。
                record["谱系ID"] = verdict.lineage_id
                record["工坊ID"] = verdict.workshop_id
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

        # 登记学徒：凭原受理复核资格；被阻断时保留原受理编号，不再发第二份入门回执。
        if action == "登记学徒":
            no = entry.get("受理编号")
            record = acceptance.find(no) if no else None
            if record is None:
                verdict = mentorship.judge_apprentice(
                    lineage_id=entry.get("lineage_id") or 0,
                    technique_id=entry.get("technique_id"),
                    stage="已确认", action="登记学徒",
                )
                record, _ = acceptance.issue(
                    module=self.MODULE, entry_id=entry_id, verdict=verdict,
                    snapshot=verdict.evidence | {
                        "lineage_id": entry.get("lineage_id"),
                        "technique_id": entry.get("technique_id"),
                        "workshop_id": verdict.workshop_id,
                    },
                )
                entry["受理编号"] = record["受理编号"]
            elif record.get("状态") in (acceptance.STATUS_PENDING, acceptance.STATUS_CONFIRMED):
                # 待确认时复核资格；公开完成的有效关系按原号找回，都不产生新回执。
                verdict = mentorship.judge_acceptance(record, stage="已确认", action="登记学徒")
            else:
                # 已撤回/已退办的凭据按原号找回，但不能再据此建立新的入门关系。
                verdict = mentorship.judge_acceptance(record, stage="已确认", action="登记学徒")
                verdict.result = mentorship.STALE
                verdict.code = "acceptance_closed"
                verdict.basis = (
                    f"受理编号 {record['受理编号']} 已{record.get('状态')}，"
                    f"不能凭过时的预看建立新的入门关系"
                )
                verdict.message = verdict.basis
            entry["师承判定"] = verdict.as_record()
            if not verdict.ok:
                basis = verdict.basis or verdict.message
                record["最近判定"] = verdict.as_record()
                entry["退办依据"] = basis
                entry["受理结果"] = verdict.as_record()
                entry["status"] = "已退办"
                entry["pending"] = False
                entry["abnormal"] = True
                return None, f"{self.ENTITY} {entry_id} 已结束待确认并退办，退办依据：{basis}"
            record["状态"] = acceptance.STATUS_CONFIRMED
            record["最近判定"] = verdict.as_record()
            if verdict.lineage_id is not None:
                record["谱系ID"] = verdict.lineage_id
            record.setdefault("记录", []).append(
                {"状态": acceptance.STATUS_CONFIRMED, "时间": verdict.checked_at, "说明": verdict.message}
            )
            entry["受理结果"] = verdict.as_record()
            entry["退办依据"] = None

        # 退办记录：结束待确认，把退办依据留在原受理上。
        if action == "退办记录":
            no = entry.get("受理编号")
            record = acceptance.find(no) if no else None
            verdict = None
            if record is not None and record.get("状态") in (
                acceptance.STATUS_PENDING, acceptance.STATUS_CONFIRMED,
            ):
                verdict = mentorship.judge_acceptance(record, action="退办记录")
                basis = verdict.basis or entry.get("退办依据") or "资格撤回，结束本次待确认"
                record["状态"] = acceptance.STATUS_RETURNED
                record["退办依据"] = basis
                record["最近判定"] = verdict.as_record()
                record["退办次数"] = int(record.get("退办次数", 0)) + 1
                record.setdefault("记录", []).append(
                    {"状态": acceptance.STATUS_RETURNED, "时间": verdict.checked_at, "说明": basis}
                )
                entry["退办依据"] = basis
                entry["受理结果"] = verdict.as_record()
                entry["师承判定"] = verdict.as_record()
            else:
                verdict = mentorship.judge_apprentice(
                    lineage_id=entry.get("lineage_id") or 0,
                    technique_id=entry.get("technique_id"),
                    stage="已退办", action="退办记录",
                )
                entry["师承判定"] = verdict.as_record()
                entry["退办依据"] = verdict.basis or "资格撤回，结束本次待确认"
                entry["受理结果"] = verdict.as_record()

        if action == "撤回记录":
            self._revoke_acceptances(entry_id, basis=f"授徒档案 {entry_id} 已撤回")

        entry["status"] = target
        entry["pending"] = target not in ({"已确认", self.STATUS_ORDER[-1]} | self.TERMINAL_STATUSES)
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "撤回记录":
            # 被撤回的旧入门可以原号找回，但不再占着待处理。
            entry["pending"] = False
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _revoke_acceptances(entry_id: int, *, basis: str) -> None:
        for record in acceptance.of_entry("apprentice", entry_id):
            if record.get("状态") in (acceptance.STATUS_PENDING, acceptance.STATUS_CONFIRMED):
                record["状态"] = acceptance.STATUS_WITHDRAWN
                record["退办依据"] = basis
                record.setdefault("记录", []).append(
                    {"状态": acceptance.STATUS_WITHDRAWN, "说明": basis}
                )

    def get_assessment_records(self, entry_id: int) -> list[dict[str, Any]]:
        """获取学徒的所有考核记录，供评级申报使用。"""
        return store.cross_ref("assessment", "apprentice_id", entry_id)

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["has_lineage"] = sum(1 for r in rows if r.get("lineage_id"))
        base["has_technique"] = sum(1 for r in rows if r.get("technique_id"))
        base["with_acceptance"] = sum(1 for r in rows if r.get("受理编号"))
        return base
