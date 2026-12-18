# CaseHub · 自动化用例管理平台

[![Tests](https://github.com/lemonTree11/casehub/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/lemonTree11/casehub/actions/workflows/test.yml)

一个从零搭起来的接口测试平台：管理用例 → 一键执行 → 看通过率。后端 FastAPI，前端单页 Vue，数据库默认 SQLite（可切 MySQL）。

当前状态：**功能开发已完结（v1）**。24 个接口、205 条自动化测试、登录鉴权、异步批量执行、执行记录记操作人、Alembic 迁移、MySQL 兼容性验证、CI 双库并行，全部完成。

**想学这个项目，从 `学习笔记.md` 开始** —— 那里有一条 7 阶段的学习路线（每个阶段都写清"读哪几个文件、动手做什么、能回答什么问题才算学会"）。README 是查手册用的，学习笔记是带路的。

---

## 环境

| 项 | 值 |
|---|---|
| Python | 3.13.17（`D:\Python313`） |
| 虚拟环境 | `D:\projects\casehub\.venv` |
| 依赖 | FastAPI 0.165 / Uvicorn 0.54 / SQLAlchemy 2.1.9 / Pydantic 2.14 / httpx 0.29 / pytest 9.2 / PyJWT 2.15 / bcrypt 5.1 / Alembic 1.20 / PyMySQL 1.2 |
| 数据库 | 默认 SQLite，文件 `D:\projects\casehub\casehub.db`（测试跑在临时库上，不碰它）；可切 MySQL 8.0（见「换 MySQL」一节） |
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
│   ├── models.py            五张表：Project / Case / Execution / Environment / User
│   ├── schemas.py           接口的输入输出模型（Pydantic）+ 通用分页容器 Page
│   ├── security.py          密码哈希、JWT 签发与校验、get_current_user 依赖
│   ├── pagination.py        分页公共实现：数总数、取当前页、算总页数
│   ├── runner.py            执行引擎：把一条用例变成一次真实 HTTP 请求
│   ├── tasks.py             后台批量执行：内存任务表 + run_batch（异步状态机）
│   ├── main.py              应用入口：建表、建默认管理员、注册路由、挂前端
│   ├── static/
│   │   ├── index.html       前端页面（样式 + 结构 + 逻辑都在里面，含登录页）
│   │   └── vue.global.prod.js  Vue 3 本地副本（不依赖 CDN）
│   └── routers/
│       ├── auth.py          登录 + 当前用户 + 默认管理员初始化
│       ├── projects.py      项目接口 + 批量执行（派活）+ 统计
│       ├── runs.py          批量执行的进度查询（GET /api/runs/{run_id}）
│       ├── cases.py         用例接口 + 单条执行 + 执行历史
│       └── environments.py  环境接口（域名 + 公共请求头）
├── tests/
│   ├── conftest.py          测试地基：库隔离、client（已登录）、anon_client、db
│   ├── test_health.py       服务探活 + 页面可达 + 库隔离自检
│   ├── test_auth.py         登录与鉴权 30 条
│   ├── test_projects.py     项目接口 14 条
│   ├── test_cases.py        用例接口 17 条
│   ├── test_environments.py 环境接口 19 条
│   ├── test_execute.py      单条执行接口 14 条
│   ├── test_batch_run.py    批量执行接口 17 条（含异步契约与轮询）
│   ├── test_stats.py        统计接口 14 条
│   ├── test_operator.py     执行记录里的操作人 6 条（横切单条/批量/历史）
│   ├── test_runner_helpers.py  执行引擎的纯函数 19 条
│   └── test_runner.py          执行引擎主流程 28 条
├── migrations/              Alembic 迁移脚本（表结构的版本历史）
│   ├── env.py               连哪个库、拿哪份结构比对（中文说明在这）
│   └── versions/            每一次结构变更一个文件，按 revision 串成链
├── alembic.ini              迁移的配置入口（纯 ASCII，原因见迁移章节）
├── pytest.ini
├── requirements.txt
├── README.md
└── casehub.db               SQLite 数据文件（首次启动自动生成）
```

## 已实现的接口

**除 `/`、`/docs`、`/api/health`、`/api/auth/login` 外，所有接口都必须带 `Authorization: Bearer <token>`，否则返回 401。**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 管理页面（自带登录页） |
| GET | `/api/health` | 健康检查（公开，供探活） |
| POST | `/api/auth/login` | 登录，返回 JWT（公开） |
| GET | `/api/auth/me` | 当前登录用户 |
| GET | `/api/projects` | 项目列表（分页） |
| POST | `/api/projects` | 新建项目 |
| GET | `/api/projects/{id}` | 项目详情 |
| PATCH | `/api/projects/{id}` | 更新项目 |
| DELETE | `/api/projects/{id}` | 删除项目（连带删用例和执行历史） |
| POST | `/api/projects/{id}/run` | 批量执行（异步，**202**，返回 `run_id`，可带 `?env_id=`） |
| GET | `/api/runs/{run_id}` | 批量执行进度（轮询用：done/total、当前用例、明细） |
| GET | `/api/projects/{id}/stats` | 项目统计（通过率 / 优先级分布 / 按天趋势） |
| GET | `/api/cases` | 用例列表（分页 + `project_id` / `priority` / `keyword` 筛选） |
| POST | `/api/cases` | 新建用例 |
| GET | `/api/cases/{id}` | 用例详情 |
| PATCH | `/api/cases/{id}` | 更新用例 |
| DELETE | `/api/cases/{id}` | 删除用例（连带删执行历史） |
| POST | `/api/cases/{id}/execute` | 执行单条用例（可带 `?env_id=`） |
| GET | `/api/cases/{id}/executions` | 执行历史（`limit` 1–100，最新在前） |
| GET | `/api/environments` | 环境列表（分页） |
| POST | `/api/environments` | 新建环境 |
| GET | `/api/environments/{id}` | 环境详情 |
| PATCH | `/api/environments/{id}` | 更新环境 |
| DELETE | `/api/environments/{id}` | 删除环境 |

### 列表接口的分页约定

三个列表接口（项目 / 用例 / 环境）返回结构完全一致，都是分页对象而不是纯数组：

```json
{
  "items": [ ... ],     // 当前页的数据
  "total": 34,          // 符合条件的总条数（不是这一页的条数）
  "page": 1,            // 当前第几页，从 1 开始
  "page_size": 20,      // 每页条数
  "pages": 2            // 总页数，total=0 时为 0
}
```

查询参数：`?page=1&page_size=20`。`page` 最小 1，`page_size` 范围 1–100，越界或非数字一律 422。

**三个容易混淆的点**：

- `total` 是**筛选后**的条数。`?project_id=1` 时 total 是该项目的用例数，不是全表条数（实现上 count 基于已带 where 的子查询）
- 页码越界不报错，返回空 `items` + 真实 `total`，由前端决定是否跳回最后一页
- `items` 和 `total` 必须分开用。前端"共 N 条"要用 `total`，用 `len(items)` 会显示成每页条数

分页逻辑集中在 `app/pagination.py`，三个接口共用同一个 `paginate()`。

## 登录鉴权

### 怎么用

```powershell
# 1. 登录换 token
$body = '{"username":"admin","password":"admin123"}'
$r = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/auth/login" -Method POST -Body $body -ContentType "application/json"
$r.access_token

# 2. 带上 token 访问业务接口
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/projects" -Headers @{ Authorization = "Bearer $($r.access_token)" }
```

页面上怎么进：打开 `http://127.0.0.1:8000/`，先看到登录框，填 `admin` / `admin123` 即可进入。

**关于回车**：账号和密码填好之后，在密码框里按回车等同于点「登录」按钮 —— 回车只是一种提交方式，不能代替输入密码。密码空着按回车，会提示"密码框读到的是空值"。

登进去之后 token 存在 `localStorage`，刷新不掉登录，点顶栏「退出」清除。

> 如果密码框里显示着圆点但还是提示"密码框读到的是空值"，那是浏览器的**假填充**：它把密码显示成圆点，实际没写进输入框的值。点进密码框、全选删掉、手动重新输入即可。

### 默认账号

首次启动时如果 `users` 表是空的，自动创建 `admin` / `admin123`。

**上线前必须改**，通过环境变量注入：

```powershell
$env:CASEHUB_ADMIN_PASSWORD = "一个够长的密码"
$env:CASEHUB_SECRET_KEY = "python -c \"import secrets; print(secrets.token_urlsafe(48))\" 的输出"
```

| 环境变量 | 作用 | 不设的后果 |
|---|---|---|
| `CASEHUB_SECRET_KEY` | JWT 签名密钥 | 用代码里的开发默认值 —— 看过源码的人都能伪造任意用户的 token |
| `CASEHUB_ADMIN_PASSWORD` | 默认管理员密码 | `admin123` |
| `CASEHUB_BCRYPT_ROUNDS` | bcrypt 代价因子 | 12（生产强度）。测试里设 4，快 256 倍 |

### 四个设计选择

**密码存 bcrypt 哈希，不存明文、也不存 MD5**
bcrypt 自带随机盐（同样密码每次哈希都不同），且"故意慢"（0.2 秒/次），暴力破解的代价随尝试次数线性上升。bcrypt 只认前 72 字节，所以 `LoginRequest` 把 password 限制在 72 字符 —— 否则用户设了 100 位密码，实际只有前 72 位生效，他自己还以为很安全。

**登录失败统一回 401 + 同一句话**
"用户不存在"和"密码错误"的提示必须一字不差，否则等于给攻击者一个用户名枚举接口。用户不存在时还会走一次假哈希，把两条路径的响应耗时拉平（防时序探测）。

**保护接口写在 APIRouter 上，不是逐个函数加**
```python
router = APIRouter(
    prefix="/api/projects",
    tags=["项目"],
    dependencies=[Depends(get_current_user)],   # 一行 = 本文件所有接口都要登录
)
```
用中间件也能做，但要自己维护"哪些路径放行"的白名单，加新路由容易漏。声明式的好处是"加保护"和"加接口"在同一个地方。

**每次请求都回库查用户，不只验签名**
token 签名有效不代表用户还有效。`get_current_user` 四步走：有没有 token → 验签和过期 → 用户还在不在 → 是否停用。这样管理员点"停用"能立刻生效，不用等 8 小时 token 自然过期。

### 前端的三个处理

- `api()` 统一注入 `Authorization` 头，401 时清 token、清业务数据、回登录页 —— 调用点不用各写一遍
- 登录接口不经过 `api()`，否则"密码输错"会被当成"登录过期"，提示自相矛盾
- 退出/失效时清空 `projects`/`cases` 等业务数据，避免换人登录时先闪一下上一个人的数据

## 数据库迁移（Alembic）

表结构不再靠手工 `ALTER TABLE`，改成版本化管理。

```
migrations/
├── env.py                         连哪个库、拿哪份结构做比对（中文注释都在这）
├── script.py.mako                 生成新迁移时的模板
└── versions/
    ├── 8de4372a3015_baseline_五张表.py          ← 第 0 版，五张表的全貌
    ├── 2357a4e03d9c_executions_env_name_补_sql_层默认值.py
    └── 288e9f882cc7_executions_加操作人_user_id_和_username.py
```

### 常用命令

```powershell
cd D:\projects\casehub
.\.venv\Scripts\python.exe -m alembic current               # 当前在哪个版本
.\.venv\Scripts\python.exe -m alembic upgrade head          # 升到最新
.\.venv\Scripts\python.exe -m alembic downgrade -1          # 退回上一版
.\.venv\Scripts\python.exe -m alembic check                 # 模型和库是否一致
.\.venv\Scripts\python.exe -m alembic history               # 版本链
```

### 改表结构的标准流程

以"给 executions 加一个 user_id"为例：

```powershell
# 1. 改 app/models.py，加上字段
# 2. 让 Alembic 对比自动生成脚本
.\.venv\Scripts\python.exe -m alembic revision --autogenerate -m "executions 加 user_id"
# 3. 打开 migrations/versions/ 下新生成的文件，人工检查一遍
#    （autogenerate 不是全自动，删表/改类型这类操作必须过一眼）
# 4. 应用
.\.venv\Scripts\python.exe -m alembic upgrade head
```

**第 3 步不能省**。自动生成的脚本会给出"它认为"的差异，但判断不了"这个字段能不能丢"——比如给一个已有数据的表加 `NOT NULL` 且没有默认值的列，脚本会照写，执行时直接失败或填进垃圾值。

### 新环境从零建库

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head   # 建出全部表
```

或者直接启动服务 —— `main.py` 会 `create_all` 建表，然后自动 `stamp` 一条"已是最新版本"，两条路都不会冲突。

### 三个坑

**alembic.ini 必须是纯 ASCII**
Python 3.13 的 configparser 在中文 Windows 上按 GBK 读文件，任何中文注释都会让**所有** alembic 命令报 `UnicodeDecodeError: 'gbk' codec can't decode`，而且报错发生在"读配置"阶段，完全看不出跟中文有关。所以这个文件里只写英文，中文说明放 `migrations/env.py`。

**env.py 必须 import models**
不导入的话 `Base.metadata` 是空的，`--autogenerate` 会认为"数据库里五张表都是多余的"，生成一堆 `drop_table`。这是最吓人的新手坑。

**compare_server_default 直接全局关掉**
这项比对（"模型里的默认值和库里的默认值一不一样"）在两个库上都只会产生假差异：SQLite 反射不到完整默认值，模型写 `server_default=""`、库里读回来是 `('')`；MySQL 反射虽然准，但同一个空串在模型里是 Python 字符串 `''`、反射回来是 SQL 文本 `TextClause('')`，照样字面不等。两个库的结果一样：`alembic check` 永远红。假差异最大的危害不是报错，而是让人习惯性无视 CI —— 所以 `env.py` 里统一 `compare_server_default=False`，代价是以后真改默认值要手工补迁移。字段类型比对（`compare_type`）保持开启。

## 换 MySQL（兼容性验证，2026-12 已完成）

目标很明确：**只验证兼容性，不搬数据**。业务数据还在 `casehub.db` 里，MySQL 这边是一套全新的空表，用来回答一个问题——"把这套代码换到 MySQL 上会不会炸"。

### 本机 MySQL 信息

```
安装目录   D:\MySQL                        版本 8.0.44
配置文件   D:\MySQL\my.ini                 port=3306  datadir=D:\MySQL\data  utf8mb4
启动方式   服务名 MySQL，但当前非管理员会话起不来（见下面"坑"）
手工启动   Start-Process D:\MySQL\bin\mysqld.exe -ArgumentList "--defaults-file=D:\MySQL\my.ini" -WindowStyle Hidden
业务库     casehub        测试库  casehub_test
账号       casehub / casehub123   （只对本机、只对这两个库有权限）
```

**root 密码是未知的**（安装时设过但现在没人记得，常见密码全试过都是 1045）。当时是用 `--init-file` 起了一次服务，在启动瞬间由服务器自己执行一段 SQL，建出 `casehub` 专用账号——这样就不用知道 root 密码，也没有动 root 的任何东西：

```sql
CREATE DATABASE IF NOT EXISTS casehub_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'casehub'@'127.0.0.1' IDENTIFIED WITH mysql_native_password BY 'casehub123';
GRANT ALL PRIVILEGES ON casehub.* TO 'casehub'@'127.0.0.1';
GRANT ALL PRIVILEGES ON casehub_test.* TO 'casehub'@'127.0.0.1';
FLUSH PRIVILEGES;
```

（`--init-file` 是 MySQL 自己的官方机制：启动时以最高权限执行指定文件里的语句，执行完不影响后续正常登录。比 `--skip-grant-tables` 安全 —— 后者在 8.0 里会自动把网络关掉，起不来。）

### 切到 MySQL 只需要两步

```powershell
# 1. 建表（跑迁移，而不是 create_all —— 顺便验证迁移脚本本身在 MySQL 上能不能跑）
$env:CASEHUB_DATABASE_URL="mysql+pymysql://casehub:casehub123@127.0.0.1:3306/casehub?charset=utf8mb4"
.\.venv\Scripts\python.exe -m alembic upgrade head

# 2. 起服务（同一个环境变量，同一个命令）
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

不设这个环境变量就还是 SQLite，两条路互不影响。想切回去，把环境变量清掉（`Remove-Item Env:\CASEHUB_DATABASE_URL`）再重启即可。

### 让测试也在 MySQL 上跑一遍

```powershell
$env:CASEHUB_TEST_DATABASE_URL="mysql+pymysql://casehub:casehub123@127.0.0.1:3306/casehub_test?charset=utf8mb4"
.\.venv\Scripts\python.exe -m pytest
```

`tests/conftest.py` 会读这个变量：设了就用你给的库（**库名必须带 `test`**，有安全阀拦着），没设就还是"临时目录 + SQLite + 跑完删掉"。两种模式共用同一套测试，不用改任何用例代码。

实测结果：**205 条全绿**（MySQL 上约 140 秒，比 SQLite 的 43 秒慢，因为每条测试都要 drop/create 五张表）。

### MySQL 暴露出的两个真问题（这才是跑这一遍的价值）

**1. SQLite 默认不检查外键，MySQL 检查**
`test_operator.py` 里原本有一条测试故意插 `case_id=0`（不存在的用例）来造假数据，注释里还写着"历史查询不 join cases，随便给个 id 也能读"。SQLite 上绿灯通过 —— 因为 SQLite 的外键约束默认是**关的**，要 `PRAGMA foreign_keys=ON` 才生效。换到 MySQL 立刻 `1452 Cannot add or update a child row`：这条测试一直在验证一条"数据库根本不允许存在"的数据。改法是先建真实用例再用真实 id，测的东西没变。

**2. 字符串默认值在 MySQL 上反射成 SQL 文本**
就是上面说的 `alembic check` 假差异，处理办法是全局关掉 `compare_server_default`。

### 两个坑

**非管理员会话起不了 MySQL 服务**
`Start-Service MySQL` 报 `Cannot open 'MySQL' service on computer '.'`，不是服务坏了，是当前 PowerShell 没有管理员权限。用 `Start-Process` 直接跑 `mysqld.exe` 就行（前台进程，关掉窗口就停；要长期跑就还是得以管理员身份启动服务）。

**强制 kill mysqld 会在错误日志里留一段吓人的崩溃栈**
`Stop-Process -Force` 相当于直接拔电源，InnoDB 关不掉会打一段 `Assertion failure: trx0sys.cc:644` 的堆栈。**数据不会坏**（下次启动会自动做 crash recovery），但日志看着像挂了。要干净退出用 `mysqladmin -u casehub -p shutdown`。

## 数据结构

**Project**：id、name（唯一）、description、created_at
**Case**：project_id、title、description、method、url、headers(JSON 字符串)、body、expected_status、expected_body、priority(P0–P3)、created_at、updated_at

**Execution**：case_id、env_id、env_name、**user_id、username**、passed、reason、expected_status、actual_status、elapsed_ms、response_body、error、executed_at

**Environment**：name（唯一）、base_url、headers(公共头)、is_default、created_at

**User**：username（唯一）、password_hash(bcrypt)、is_active、created_at

关系：项目 1 — N 用例，用例 1 — N 执行记录，两者都配了 cascade（删父连带删子）。执行记录与环境**不设外键**，只存 `env_id + env_name` 副本，环境改名或删除后历史仍可读。

**执行记录与用户也不设外键**，同样存 `user_id + username` 两份：`username` 是"执行那一刻"的名字快照，用户改名后历史不变（和 `env_name` 一个思路）；`user_id` 允许为空，因为加这两列之前的老记录不知道自己是谁跑的 —— 硬填假值等于伪造数据。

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

**"谁跑的"要在请求线程里交给后台**
单条执行在路由里直接拿到 `Depends(get_current_user)` 的 User，写库时填上即可；批量执行是后台线程跑的，而**后台线程没有请求上下文**，拿不到那个 User。所以 `POST .../run` 必须在请求线程里把 `user_id + username` 塞进任务对象，后台写记录时再从任务上取。漏了这一步，功能一切正常，只是历史里"谁跑的"永远空着 —— 手工点页面发现不了，只能靠测试挡。

**通过率的口径要分清**
"当前通过率"按**每条用例最近一次**执行算（当前健康度）；"按天趋势"按**当天所有记录**算（历史活跃度）。两者可能不一致，那是正常的。

## 自动化测试

24 个接口 + 执行引擎全部有覆盖，共 **205 条**，全量跑完约 41 秒。

### 怎么跑

```powershell
cd D:\projects\casehub

# 全量（推荐，pytest.ini 已配好路径，不需要额外参数）
D:\projects\casehub\.venv\Scripts\python.exe -m pytest

# 只跑某个文件
... -m pytest tests/test_stats.py

# 只跑某一条
... -m pytest tests/test_stats.py::test_stats_counts_only_latest_execution

# 失败后只重跑上次挂的
... -m pytest --last-failed

# 看每条的耗时（找慢测试）
... -m pytest --durations=10
```

> **注意**：一定用 `.venv\Scripts\python.exe`。PATH 里的 `python` 是全局解释器，没装 pytest 和 httpx。

**PyCharm 里跑**：`Settings → Tools → Python Integrated Tools → Testing → Default test runner` 改成 **pytest**，然后右键 `tests` 目录 → `Run 'pytest in tests'`。不改成 pytest 的话，PyCharm 会用 unittest 方式去跑，出现"找不到测试"的情况。

### CI：每次 push 自动跑两遍

`.github/workflows/test.yml` 配了两个 job，往 `main` 推代码时**并行**跑：

| job | 环境 | 干什么 | 耗时 |
|---|---|---|---|
| `SQLite / ubuntu` | 纯净 Ubuntu，不装数据库 | 跑完整 205 条（临时 SQLite） | 约 1 分钟 |
| `MySQL 8.0 / ubuntu` | 额外起一个 `mysql:8.0` 容器 | 同样 205 条跑在真 MySQL 上；再在一个**空库**上跑 `alembic upgrade head` + `alembic check` | 约 3–4 分钟 |

看结果去仓库的 **Actions** 标签页，两个 job 各一个绿勾；红了点进去能直接看到是"代码问题"还是"只有 MySQL 才炸"。失败还能下载 `pytest-report-sqlite` / `pytest-report-mysql` 两个 artifact（JUnit XML）。

**为什么是两个独立 job 而不是 matrix**：service（MySQL 容器）是 job 级配置，matrix 里没法只给一个分支开，SQLite 那条也会白起一个 MySQL；而且 GitHub 的 Windows runner **不支持 service container**，将来加 Windows 时 MySQL 那条也只能留在 Linux。分开写，红绿一眼看清。

**为什么 MySQL 那条要多验一次迁移**：测试用 `drop_all + create_all` 建表（以模型为准），真实上线用 `alembic upgrade head`（以迁移脚本为准）。两条路的 DDL 不一样，只测前者等于没验迁移 —— "测试全绿、上线建表失败"就是这么来的。

**为什么只跑 Linux**：本机是 Windows，日常开发本来就一直在 Windows 上验证；CI 补的是"换到 Linux 还能不能跑"这块盲区。想同时跑 Windows，给 job 加 `strategy: matrix: os: [ubuntu-latest, windows-latest]` + `runs-on: ${{ matrix.os }}`（MySQL 那条加不了，见上）。

建议一次只引入一个变量 —— 先让 Linux 单跑绿了再加系统，红了才好定位是代码问题还是系统差异。

**加 MySQL job 时踩的两个坑**

1. **`services.options` 只能写 docker 参数，不能写容器里 mysqld 的参数**。一开始写了 `--default-authentication-plugin=mysql_native_password`，job 在 `Initialize containers` 就挂，报 `Exit code 125` —— 因为这串东西会被原样拼到 `docker create` 的命令行里、位置在镜像名之前，docker 把它当成自己的参数，不认识就直接退出。Actions 的 service 也不支持自定义 `command`，所以容器内 mysqld 的启动参数根本没法传。
2. **MySQL 8 默认认证插件是 `caching_sha2_password`，PyMySQL 用它需要 `cryptography`**。本机 `my.ini` 配的是老式 `mysql_native_password`，所以本地不加也能连；到 CI（官方镜像、默认插件）第一连就报 `cryptography is required for sha256_password or caching_sha2_password auth methods`。解法不是去改容器，而是把 `cryptography` 加进 `requirements.txt` —— 顺带更接近真实环境，现实里的 MySQL 8 默认就是这个插件。

| 文件 | 条数 | 重点守的东西 |
|---|---|---|
| `test_health.py` | 4 | 服务活着、页面能打开、**测试库确实是隔离的** |
| `test_auth.py` | 30 | **不登进不来**、签名/过期/停用全拦、用户名枚举防护、`alg=none` 伪造 |
| `test_projects.py` | 15 | PATCH 只改传了的字段、删项目连带删用例、重名 409（**改名撞名也必须是 409 不是 500**） |
| `test_cases.py` | 17 | 三条件叠加筛选、PATCH 不能把用例挪到别的项目、headers 允许任何字符串 |
| `test_environments.py` | 19 | **全局只有一个默认环境**、删环境后历史记录仍可读 |
| `test_execute.py` | 14 | 单条执行的环境传递、失败也落库、执行历史只返回自己的 |
| `test_batch_run.py` | 17 | 空项目不报错、逐条落库、**跨项目隔离**、异步契约（202 / 轮询 / 任务失效 / 排队期删除用例） |
| `test_stats.py` | 14 | 通过率只认最近一次、"最近一次"按 id 判、趋势限 7 天 |
| `test_operator.py` | 6 | **"谁跑的"三处都要写对**：单条执行、批量执行（后台线程）、历史接口；换个人跑记录的必须是那个人；老记录 NULL 不炸；改名后历史仍是旧名（快照） |
| `test_pagination.py` | 22 | 默认值、页与页不重叠、**total 是筛选后的数**、总页数向上取整、越界、参数校验 |
| `test_runner_helpers.py` | 19 | 三个纯函数 `_parse_headers` / `_parse_body` / `_build_url` 的全部分支 |
| `test_runner.py` | 28 | 执行引擎主流程（打桩成假 HTTP 客户端）、超时与异常兜底 |

**挑选标准**：优先测"手工点页面测不出来"的那类。比如 PATCH 只改传了的字段 —— 前端总是把全部字段一起提交，在页面上永远点不出这个 bug；但换成第三方调用方只传 `name`，就会暴露。这类测试才是真正有价值的，不是把接口点一遍换个说法。

### 三层隔离：测试永远碰不到你的真实数据

这是整套测试最重要的部分。设计上串了三道防线：

**第一道：把库地址指到临时目录**
`conftest.py` 在**所有 import 之前**设 `CASEHUB_DATABASE_URL`，指向系统临时目录下的 `casehub_test_xxxx/test.db`。
必须放在 import 前面 —— `database.py` 在**被导入的那一刻**就生成 engine 了，导入之后再改环境变量已经晚了。

**第二道：安全阀**
import 完成后立刻检查 `engine.url`，一旦发现不包含 `casehub_test_` 就抛 `RuntimeError` 直接中止。
这是防呆：万一环境变量名拼错、隔离失效，第 2 个测试就会在你真实的 `casehub.db` 上增删数据。宁可让测试跑不起来，也不能默默污染数据。

**第三道：每个测试重建表**
`clean_db` fixture 加了 `autouse=True`，每条测试开始前 `drop_all + create_all`，然后补建默认管理员（`drop_all` 会把 admin 一起删掉，不补的话所有测试都会因登录失败而挂）。
这样第 2 条测试永远看不到第 1 条留下的数据，不用去猜"上一条到底插了几条"。
SQLite 删除重建空表是毫秒级，205 条约 41 秒，这个代价可以接受。换成 MySQL 后这套做法会明显变慢，那时一般改成"事务回滚"方案。

跑完测试后可以顺手核对一下生产库有没有被动过：

```powershell
.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('casehub.db'); print([(t, c.execute('select count(*) from '+t).fetchone()[0]) for t in ('projects','cases','executions','environments','users')])"
```

正常应该稳定输出 `3 / 9 / 43 / 2 / 1`，跑一百遍测试也不会变。

### 三个 fixture 的分工

| fixture | 相当于 | 用来干什么 |
|---|---|---|
| `client` | 假浏览器（**已登录**） | **验证**接口行为。进 `with` 时先登录一次，把 token 写进默认请求头，所以现有测试不用逐个传 token |
| `anon_client` | 陌生人 | 专测 401：没登录就该进不来 |
| `db` | 上帝视角 | **准备**前提数据、**核查**副作用，不参与验证接口结果 |
| `clean_db` | 保洁 | 每条测试前清空重建 + 补建 admin，`autouse` 不用声明 |

`client` 用的是 Starlette 的 `TestClient`，不会真开端口，是把请求直接递进 app —— 所以不需要先启动 uvicorn，也不会有端口占用问题。

`db` 有个使用纪律：不能拿它去"验证"接口的结果。那等于绕过被测对象自己证明自己。它只负责造数据（比如想测"删用例会不会连带删执行记录"，得先有执行记录）和最后的事实核查（`db.query(Execution).count() == 3`）。

### 两个核心手法

**手法一：外部依赖打桩**

执行引擎会真的发 HTTP 请求。测试里如果真发，会慢、会依赖网络、还会打到别人的服务上。所以替换掉：

```python
# test_runner.py：替换 httpx.Client
monkeypatch.setattr(runner.httpx, "Client", FakeClient)

# test_execute.py / test_batch_run.py：替换路由里导入的执行函数
monkeypatch.setattr("app.routers.cases.run_case", fake_run)
monkeypatch.setattr(tasks, "run_case", fake_run)   # 执行逻辑已搬到 app.tasks
```

**这里有个必须理解的知识点：改哪个名字。**
`cases.py` 里写的是 `from ..runner import execute_case as run_case`。这行执行完，`run_case` 这个名字就已经绑定在 `cases` 模块的命名空间里了。之后再改 `app.runner.execute_case`，对 `cases` 毫无影响 —— 它手里握着的是旧引用。**必须改它自己命名空间里的那个名字。**

同理，`test_runner.py` 只替换 `runner.httpx.Client`，不替换整个 `httpx` 模块。因为异常兜底还要用真的 `httpx.TimeoutException` / `HTTPError`，整个换掉就没法测超时分支了。

`FakeClient` 用类属性 `response` / `error` / `captured` 控制行为，因为 `execute_case` 内部是 `with httpx.Client(...) as client` 现 new 的实例，测试拿不到这个对象，只能通过类属性下指令。

**手法二：直接写库造历史**

统计接口要测"按天聚合"，但执行记录的 `executed_at` 默认是"插入时的当前时间"。所有记录都是"现在"，趋势图永远只有一个点。

解决办法是造记录时显式传时间，它会覆盖 `models.py` 里 `server_default=func.now()`：

```python
record = Execution(case_id=cid, passed=False)
record.executed_at = datetime(2026, 12, 1, 9, 0, 0)   # 覆盖默认值
db.add(record); db.commit()
```

有了这个，就能造出"8 天数据"验证趋势只取最近 7 天，也能造出"一条用例先挂 3 次再成功 1 次"验证通过率口径。

### 写测试时踩的坑

- **测试库删不掉**：第一版只写 `shutil.rmtree(..., ignore_errors=True)`，每次跑完都残留一个 `test.db`。原因是 SQLAlchemy 连接池没释放，Windows 锁住了 .db 文件（Linux 允许删正被打开的文件，所以这坑只在 Windows 出现）。修法是先 `engine.dispose()` 再带 0.2 秒间隔重试 5 次
- **两次建同名项目撞 409**：`test_execute.py` 里同一测试内两次调 `_create_project`，名字一样，第二次返回 409 拿不到 id，报 `KeyError: 'id'`。修法是模块级 `itertools.count` 计数器，名字带上序号
- **断言写错而不是代码写错**：`test_timeout_returns_result_not_raises` 一开始断言 `error == "ReadTimeout"`，实际 `runner.py` 里统一记成 `"TimeoutException"`（对用户来说四种超时都只有"接口太慢"一句话有用）。改的是测试，并把这个设计决定写进了注释
- **用内存库 `:memory:` 行不通**：SQLite 的内存库是"每个连接一个独立空库"，`create_all` 建的表在另一个连接里看不到。只能用临时文件

### 加新接口时怎么配测试

照着这个清单走，不用重新想：

1. 在对应的 `test_xxx.py` 里加函数，名字 `test_动作_条件`
2. 需要的 fixture 写进参数：`def test_xxx(client, db):`
3. **至少四条**：正常路径、不存在（404）、参数非法（422）、副作用（查库确认真的改了）
4. 有副作用的接口，用 `db` 查一遍真实结果，别只看状态码
5. 涉及"只能有一个"这类全局约束的，造两条数据交叉验证
6. 改了 `models.py` 的字段后，跑一遍全量 —— `clean_db` 会重建表，字段漏改会立刻暴露

> 状态码 200 只说明"请求处理完了"，不说明"事情做对了"。批量执行那条 `test_run_uses_default_environment` 里最关键的断言不是状态码，而是 `fake_run[0]["base_url"]` —— 如果忘了把环境地址传下去，接口照样返回漂亮的 200，但环境功能其实已经废了。

## 踩过的坑（都在代码注释里写明了）

- `create_all` 只建不存在的表，**不会给已有表加列**。以前靠手工 `ALTER TABLE`（给 `executions` 加 `env_id/env_name` 那次就是这么干的，还留下了跟模型不一致的默认值），现在统一走 Alembic
- 手工 `ALTER TABLE` 留下的 `DEFAULT ''` 和模型里的 `default=""` 不是一回事：前者是 SQL 层，后者只在 ORM 构造 INSERT 时生效。两边不一致时 `alembic check` 会一直报警
- `python app\runner.py` 直接跑会报相对导入错误，必须 `-m app.runner`
- 用系统 PATH 里的 `python` 找不到 httpx，依赖都在 `.venv`
- 全局 `select { min-width: 260px }` 会把表单里的小下拉一起撑坏 —— 全局选择器影响面比想象的大
- 请求头写错 JSON 时，执行器会**静默降级成空头**继续跑，所以前端提交前先 `JSON.parse` 校验
- 单个执行是同步的（一条几百毫秒，异步反而多一次往返）；**批量执行已异步**
- `insert into users` 前忘了 `create_all` 不会改已有表 —— 新增 `users` 是**建新表**，所以不用迁移；但以后给 `users` 加列就必须 ALTER
- JWT 的 `sub` 必须是**字符串**。传 `int` 时 PyJWT 校验会报 `Subject must be a string`，token 直接作废
- `bcrypt` 只认前 72 字节，超长部分静默丢弃。所以登录接口在 Pydantic 层就把密码限制到 72 字符
- 测试里每条用例都走一次登录，`rounds=12` 会让 205 条测试多花 40 秒。解法是把 `CASEHUB_BCRYPT_ROUNDS` 设成 4（只在 conftest 里设，生产默认仍是 12）

## 下一阶段计划

已完成：

- ✅ **pytest 自动化测试**：205 条，独立测试库 + 依赖覆盖，24 个接口全覆盖
- ✅ **列表分页**：三个列表接口统一分页结构，前端带翻页条
- ✅ **用例搜索与筛选**：标题关键词（防抖 300ms）+ 优先级下拉，翻页时保留条件
- ✅ **GitHub Actions**：每次推送 main 自动在 Linux 上跑全量测试
- ✅ **登录鉴权**：JWT + bcrypt，三组业务路由全部受保护，前端登录页 + 自动续期校验
- ✅ **Alembic 迁移**：表结构版本化，baseline + 自动生成，`alembic check` 保证模型和库一致
- ✅ **批量执行异步化**：POST 返回 202 + `run_id`，后台线程跑，前端 0.8 秒轮询一次进度条
- ✅ **执行记录记操作人**：`executions` 加 `user_id + username`（第三个迁移），单条与批量两条链路都写对
- ✅ **MySQL 兼容性验证**：只切 URL + 一条环境变量让全量测试跑在 MySQL 上，205 条全绿；顺带揪出两条只有 MySQL 才暴露的问题（见「换 MySQL」一节）

待做（按建议顺序）：

1. 日志、`.env` 配置、Docker 打包
2. 用户管理页 —— 现在只有 admin 一个账号，加人得手动改库（`test_operator.py` 里就是直接往库里插了个 alice）
3. 任务状态落库（`runs` 表）+ 队列 —— 目前任务只存进程内存，重启就丢，也不支持多 worker
4. 数据搬家（真要把 SQLite 的存量数据迁到 MySQL 时才需要，现阶段的库是空的，不着急）

## 项目状态：v1 完结

**做完的（可交付）**：

| 能力 | 状态 |
|---|---|
| 用例管理：项目 / 用例 / 环境三层 CRUD | ✅ 24 个接口，全部分页一致、PATCH 局部更新 |
| 执行：单条同步 + 项目批量异步（202 + 轮询） | ✅ 带进度条、逐条落库、记操作人与环境副本 |
| 鉴权：JWT + bcrypt，前端登录遮罩与 401 兜底 | ✅ 三组业务路由全保护 |
| 统计：项目通过率 + 7 天趋势 | ✅ 口径分清"最新一次"与"当天全部" |
| 质量：205 条自动化测试 + 双库 CI | ✅ SQLite 41 秒 / MySQL 140 秒，全绿 |
| 结构管理：Alembic 三个迁移 | ✅ `alembic check` 两库都干净 |
| 换库：只切 `CASEHUB_DATABASE_URL` | ✅ MySQL 8.0 实测通过 |

**没做、属于 v2 的**（清单见上一节"待做"）：日志、`.env`、Docker、用户管理页、任务落库、数据搬家。

**怎么读这份代码**：看 `学习笔记.md` 的「四、学习路线：7 个阶段」—— 按依赖顺序排的，每阶段都有"读哪几个文件 → 动手改什么 → 能回答什么问题"。

## 批量执行为什么是异步的

改之前 `POST /api/projects/{id}/run` 是同步的：请求进来，一条一条跑完才返回。
10 条用例每条 1 秒，浏览器转 10 秒圈；100 条直接撞上超时，用户以为"点了没反应"，实际服务端还在跑。

现在拆成两步：

```
POST /api/projects/1/run          → 202  {run_id, status:"pending", total:9}   （约 10 毫秒）
GET  /api/runs/{run_id}           → 200  {status:"running", done:4, passed:3, failed:1,
                                          current_case_title:"查询用户详情", results:[...]}
GET  /api/runs/{run_id}           → 200  {status:"finished", done:9, passed:7, failed:2, duration_ms:3120}
```

请求线程只做三件事：校验项目/环境存在 → 查出用例 id 列表 → 登记任务并 `background.add_task(...)`。
真正跑用例的是 `app/tasks.py` 的 `run_batch`，在响应发出之后才启动（Starlette 把同步函数丢进线程池，不阻塞事件循环）。

**几个刻意的取舍**

| 决定 | 理由 |
|---|---|
| 任务状态存内存字典，不落库 | 零依赖零迁移，能先把"状态机"这件事看明白。代价：重启丢失、多 worker 不共享 —— 单 worker 自用足够。要做生产级就落 `runs` 表 + Celery/RQ |
| 后台逐条 `commit` | 一次性提交会让"进度 10/10、库里 0 条"这种假状态出现。逐条提交，进度和库同步。代价是每条多一次 IO |
| 用例 id 列表在**请求里**查好 | 否则跑到一半新建的用例会被莫名其妙也跑掉，而进度条的分母还是老数字，最后 `done > total` |
| 排队期间被删的用例算一条失败 | `total` 已定死，`done` 必须往上走，否则进度条永远差一格卡在 90% |
| 单条执行保持同步 | 一次请求几百毫秒，异步化只是多一次往返，更慢 |

**前端轮询用递归 `setTimeout` 而不是 `setInterval`**：`setInterval` 不管上一次请求回没回来，到点就再发，网络一慢请求会堆积然后一股脑返回；递归写法是"上一次回来了再等 0.8 秒"，天然不会叠加。

**任务丢了的提示**：服务重启后轮询会拿到 404，前端专门提示"任务已失效（后端可能重启过），请重新执行"，并停止轮询 —— 不然会每 0.8 秒弹一次错。

## 为什么这样分层

- `models.py` 管"数据库里怎么存"，`schemas.py` 管"接口上怎么传"。两者分开，改表结构不会直接破坏接口契约
- `runner.py` 是纯函数：不碰数据库、不依赖 FastAPI，可以脱离整个项目单独测（文件末尾有自测入口）
- `tasks.py` 单独一层：它是"后台任务"这件事的实现，不放在 router 里 —— router 只负责派活和查进度，两边职责清楚
- `routers/` 按业务域拆文件，加功能只是新增文件，不动老代码
- `get_db` 用依赖注入，每个请求独立 Session，请求结束自动关闭，不会连接泄漏
- 前端单文件不拆模块，是因为本机没有 Node，且现阶段目标是"打通链路"而不是"学构建工具"



