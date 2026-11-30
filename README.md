# CaseHub · 自动化用例管理平台

一个从零搭起来的接口测试平台：管理用例 → 一键执行 → 看通过率。后端 FastAPI，前端单页 Vue，数据库 SQLite。

当前进度：**后端功能完整 + 前端页面可用**（7 个功能模块已落地并推送）。

---

## 环境

| 项 | 值 |
|---|---|
| Python | 3.13.17（`D:\Python313`） |
| 虚拟环境 | `D:\projects\casehub\.venv` |
| 依赖 | FastAPI 0.165 / Uvicorn 0.54 / SQLAlchemy 2.1.9 / Pydantic 2.14 / httpx 0.29 |
| 数据库 | SQLite，文件 `D:\projects\casehub\casehub.db` |
| 前端 | Vue 3.5.13 全局构建版，本地存放，无 Node、无构建步骤 |

## 启动

```powershell
cd D:\projects\casehub
D:\projects\casehub\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

启动后打开浏览器：

- **管理页面**：http://127.0.0.1:8000/
- **接口调试**：http://127.0.0.1:8000/docs
- **健康检查**：http://127.0.0.1:8000/api/health

> 注意：一定要用 `.venv\Scripts\python.exe`，不要用系统 PATH 里的 `python`。
> 后者是全局解释器，没装 httpx，会报 `ModuleNotFoundError`。

## 目录结构

```
casehub/
├── app/
│   ├── database.py          数据库连接、会话工厂、Base、get_db 依赖注入
│   ├── models.py            四张表：Project / Case / Execution / Environment
│   ├── schemas.py           接口的输入输出模型（Pydantic）
│   ├── runner.py            执行引擎：把一条用例变成一次真实 HTTP 请求
│   ├── main.py              应用入口：建表、CORS、注册路由、挂前端
│   ├── static/
│   │   ├── index.html       前端页面（样式 + 结构 + 逻辑都在里面）
│   │   └── vue.global.prod.js  Vue 3 本地副本（不依赖 CDN）
│   └── routers/
│       ├── projects.py      项目接口 + 批量执行 + 统计
│       ├── cases.py         用例接口 + 单条执行 + 执行历史
│       └── environments.py  环境接口（域名 + 公共请求头）
├── requirements.txt
├── README.md
└── casehub.db               SQLite 数据文件（首次启动自动生成）
```

## 已实现的接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 管理页面 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/projects` | 项目列表 |
| POST | `/api/projects` | 新建项目 |
| GET | `/api/projects/{id}` | 项目详情 |
| PATCH | `/api/projects/{id}` | 更新项目 |
| DELETE | `/api/projects/{id}` | 删除项目（连带删用例和执行历史） |
| POST | `/api/projects/{id}/run` | 批量执行项目下所有用例（可带 `?env_id=`） |
| GET | `/api/projects/{id}/stats` | 项目统计（通过率 / 优先级分布 / 按天趋势） |
| GET | `/api/cases` | 用例列表（支持 `project_id` / `priority` / `keyword`） |
| POST | `/api/cases` | 新建用例 |
| GET | `/api/cases/{id}` | 用例详情 |
| PATCH | `/api/cases/{id}` | 更新用例 |
| DELETE | `/api/cases/{id}` | 删除用例（连带删执行历史） |
| POST | `/api/cases/{id}/execute` | 执行单条用例（可带 `?env_id=`） |
| GET | `/api/cases/{id}/executions` | 执行历史（`limit` 1–100，最新在前） |
| GET | `/api/environments` | 环境列表 |
| POST | `/api/environments` | 新建环境 |
| GET | `/api/environments/{id}` | 环境详情 |
| PATCH | `/api/environments/{id}` | 更新环境 |
| DELETE | `/api/environments/{id}` | 删除环境 |

## 数据结构

**Project**：id、name（唯一）、description、created_at

**Case**：project_id、title、description、method、url、headers(JSON 字符串)、body、expected_status、expected_body、priority(P0–P3)、created_at、updated_at

**Execution**：case_id、env_id、env_name、passed、reason、expected_status、actual_status、elapsed_ms、response_body、error、executed_at

**Environment**：name（唯一）、base_url、headers(公共头)、is_default、created_at

关系：项目 1 — N 用例，用例 1 — N 执行记录，两者都配了 cascade（删父连带删子）。执行记录与环境**不设外键**，只存 `env_id + env_name` 副本，环境改名或删除后历史仍可读。

## 几个关键设计

**用例管路径，环境管域名**
用例里写 `/login`，执行时拼上环境的 `http://127.0.0.1:8000`。切环境只换 `env_id`，不用逐条改用例。
例外：用例写的是完整地址（`https://...`）时，环境对它不生效 —— 这是刻意留的"固定打某个外部接口"通道。

**请求头两层合并**
环境的公共头打底，用例自己的头覆盖同名项。公共 `Authorization` 配一次，所有用例自动带上。

**断言只做两条**
状态码是否相符、响应体是否包含指定关键字。够用且清楚，比"全等比较"实用得多（响应里常有时间戳、随机 id）。

**每次执行都留档**
执行结果单独存 `executions` 表，不塞进 `cases`。一条用例反复跑，历史能看到"是不是刚改完就挂了"。

**通过率的口径要分清**
"当前通过率"按**每条用例最近一次**执行算（当前健康度）；"按天趋势"按**当天所有记录**算（历史活跃度）。两者可能不一致，那是正常的。

## 踩过的坑（都在代码注释里写明了）

- `create_all` 只建不存在的表，**不会给已有表加列**。给 `executions` 加 `env_id/env_name` 时是用 SQLite `ALTER TABLE` 手工迁移的
- `python app\runner.py` 直接跑会报相对导入错误，必须 `-m app.runner`
- 用系统 PATH 里的 `python` 找不到 httpx，依赖都在 `.venv`
- 全局 `select { min-width: 260px }` 会把表单里的小下拉一起撑坏 —— 全局选择器影响面比想象的大
- 请求头写错 JSON 时，执行器会**静默降级成空头**继续跑，所以前端提交前先 `JSON.parse` 校验
- 单个/批量执行都是同步阻塞，用例多时会等较久（改异步是后续计划）

## 下一阶段计划

1. **pytest 自动化测试**：给现有接口和执行引擎补测试，独立测试库 + 依赖覆盖
2. 列表分页与搜索（撑住几百条用例）
3. 登录鉴权（JWT + 密码哈希）
4. SQLite → MySQL，引入 Alembic 迁移
5. 执行改异步（后台任务 + 轮询进度）
6. 日志、`.env` 配置、Docker、GitHub Actions

## 为什么这样分层

- `models.py` 管"数据库里怎么存"，`schemas.py` 管"接口上怎么传"。两者分开，改表结构不会直接破坏接口契约
- `runner.py` 是纯函数：不碰数据库、不依赖 FastAPI，可以脱离整个项目单独测（文件末尾有自测入口）
- `routers/` 按业务域拆文件，加功能只是新增文件，不动老代码
- `get_db` 用依赖注入，每个请求独立 Session，请求结束自动关闭，不会连接泄漏
- 前端单文件不拆模块，是因为本机没有 Node，且现阶段目标是"打通链路"而不是"学构建工具"
