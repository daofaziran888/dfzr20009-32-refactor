/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  /** 本次师承动作的判定结果（谱系/授徒共用）。 */
  师承判定?: MentorshipVerdict
  /** 本工作台发出的受理编号，可按原号找回。 */
  受理编号?: string
  退办依据?: string | null
  [field: string]: unknown
}

export type MentorshipVerdict = {
  结果: 'accept' | 'blocked' | 'stale'
  代码: string
  工作台: 'lineage' | 'apprentice'
  动作: string
  谱系ID: number | null
  工坊ID: number | null
  阶段: string
  说明: string
  退办依据: string | null
  受理编号: string | null
  核对时间: string | null
}

export type Acceptance = {
  受理编号: string
  工作台: 'lineage' | 'apprentice'
  记录ID: number
  谱系ID: number | null
  工坊ID: number | null
  状态: '待确认' | '已确认' | '已撤回' | '已退办'
  退办依据: string | null
  重试次数: number
  退办次数: number
  最近判定?: MentorshipVerdict
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
