# CaseHub · 自动化用例管理平台

一个从零开始的练手项目：把接口测试用例管起来，逐步长成能跑、能出报告的平台。

当前进度：**第 1 阶段完成（用例增删改查）**

---

## 环境

| 项 | 值 |
|---|---|
| Python | 3.13.17（`D:\Python313`） |
| 虚拟环境 | `D:\projects\casehub\.venv` |
| 依赖 | FastAPI 0.165 / SQLAlchemy 2.1.9 / Uvicorn |
| 数据库 | SQLite，文件 `D:\projects\casehub\casehub.db` |

## 启动

```powershell
cd D:\projects\casehub
D:\projects\casehub\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

启动后打开浏览器：

- 接口调试页面：http://127.0.0.1:8000/docs
- 健康检查：http://127.0.0.1:8000/api/health

## 目录结构

```
casehub/
├── app/
│   ├── database.py     数据库连接、Session、Base
│   ├── models.py       表结构（Project / Case）
│   ├── schemas.py      接口的输入输出模型
│   ├── main.py         应用入口、建表、注册路由
│   └── routers/
│       ├── projects.py 项目接口
│       └── cases.py    用例接口
├── requirements.txt
└── casehub.db          SQLite 数据文件（首次启动自动生成）
```

## 已实现的接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/projects` | 项目列表 |
| POST | `/api/projects` | 新建项目 |
| GET | `/api/projects/{id}` | 项目详情 |
| PATCH | `/api/projects/{id}` | 更新项目 |
| DELETE | `/api/projects/{id}` | 删除项目 |
| GET | `/api/cases` | 用例列表（支持 project_id / priority / keyword 筛选） |
| POST | `/api/cases` | 新建用例 |
| GET | `/api/cases/{id}` | 用例详情 |
| PATCH | `/api/cases/{id}` | 更新用例 |
| DELETE | `/api/cases/{id}` | 删除用例 |

## 数据结构

**Project（项目）**：id、name、description、created_at

**Case（用例）**：
- project_id、title、description
- method、url、headers、body
- expected_status、expected_body
- priority（P0/P1/P2/P3）
- created_at、updated_at

## 下一阶段计划

1. **执行引擎**：按 `method + url + headers + body` 真正发起请求，比对 `expected_status` / `expected_body`，落执行结果表
2. **批量执行**：一个项目下所有用例顺序跑，产出汇总
3. **前端**：Vue 3 + Element Plus，用例列表 / 编辑 / 执行 / 报告
4. **部署**：Docker + CI

## 为什么这样分层

- `models.py` 管"数据库里怎么存"，`schemas.py` 管"接口上怎么传"。两者分开，改表结构不会直接破坏接口契约。
- `routers/` 按业务域拆文件，一个文件管一类资源，后续加"执行""报告"只是新增文件，不动老代码。
- `get_db` 用依赖注入，每个请求独立 Session，请求结束自动关闭，不会连接泄漏。
