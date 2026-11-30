# 非遗工坊传承平台

非遗传承人、大师和学员在工坊传承平台中管理谱系关系、技艺步骤与授徒考核，确保手工技艺按代际脉络完整传承。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 工坊名录 | `workshop` | 工坊 | 工坊名称、所属流派、创办年份 |
| 谱系脉络 | `lineage` | 谱系节点 | 师承关系、代际层数、入门年份 |
| 技艺步骤 | `technique` | 技艺条目 | 工序名称、使用工具、标准时长 |
| 授徒记录 | `apprentice` | 授徒档案 | 学员姓名、入门时间、所学技艺 |
| 作品收录 | `artifact` | 作品 | 作品名称、创作年份、所用技法 |
| 展览排期 | `exhibition` | 展项 | 展览名称、展期起止、参展作品 |
| 评级申报 | `review` | 申报材料 | 申报级别、技艺类别、推荐单位 |
| 传承经费 | `funding` | 经费记录 | 拨款来源、金额、用途说明 |
| 培训课程 | `training` | 课程 | 课程名称、授课师傅、学时安排 |
| 考核评估 | `assessment` | 考核记录 | 考核项目、参评学员、评分结果 |
| 媒体报道 | `media` | 报道记录 | 媒体名称、报道标题、发布时间 |
| 档案归档 | `archive` | 档案 | 档案分类、存放位置、密级标识 |
| 交流访问 | `exchange` | 交流记录 | 来访单位、交流主题、接待日期 |
| 技艺对比 | `comparison` | 对比记录 | 对比对象、差异要点、参考流派 |
| 原料采购 | `material` | 采购记录 | 原料名称、产地来源、采购数量 |
| 工具养护 | `tool_maintenance` | 养护记录 | 工具名称、养护方式、养护周期 |
| 成果发布 | `publish` | 发布记录 | 成果类型、发布平台、发布日期 |
| 社区推广 | `community` | 推广活动 | 活动名称、受众群体、举办日期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 师承判定与受理凭据

谱系脉络与授徒记录共用 `app/services/mentorship.py` 的师承判定，判定只认实际关联 ID
与状态，各自在记录上留下 `师承判定` / `受理编号` / `退办依据`。受理凭据由
`app/services/acceptance.py` 保管，按原受理编号公开找回：

| 接口 | 用途 |
| --- | --- |
| `POST /api/mentorship/preview` | 预看：返回本工作台的师承判定与快照指纹 |
| `POST /api/mentorship/accept` | 按预看受理发号，同一记录同一动作只发一次 |
| `GET /api/mentorship/acceptances/{no}` | 按原号找回，并显示来源工作台 |
| `POST /api/mentorship/acceptances/confirm` | 确认回执；资格撤回则结束待确认并给退办依据 |
| `POST /api/mentorship/acceptances/return` | 资格撤回时结束待确认并给出退办依据 |
| `POST /api/mentorship/acceptances/retry` | 授徒被阻断时按原受理改选可用分脉，原号不变 |
| `POST /api/mentorship/acceptances/handoff` | 把受理交接到实际承接分脉，原号不变 |
| `POST /api/mentorship/acceptances/verify` | 核对两张凭据分别来自哪个工作台、是否同链 |

受理与业务记录在同一事务内写入；撤回后旧预看不能建立新的师承关系。谱系脉络新增
`退办记录` 动作与 `已退办` 状态；既有登记字段、错误文案与成功状态保持不变。
