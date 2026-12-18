"""
【这个文件是干什么的】应用入口 —— 把所有零件装配成一个能跑的服务。

它是整个项目的"总装车间"，依次做五件事：
    1. 建表        ：让数据库里存在 projects / cases / executions / environments 四张表
    2. 造 app      ：创建 FastAPI 应用对象，设标题、描述、版本
    3. 装中间件    ：加 CORS，让前端能跨域调接口
    4. 挂路由      ：把 projects / cases / environments 三组接口注册进来
    5. 挂前端      ：把 static 目录暴露成静态资源，并让 "/" 返回页面

【启动方式】
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --reload --port 8000

    这句命令的读法：
        -m uvicorn          ：以模块方式运行 uvicorn 服务器
        app.main:app        ：去 app/main.py 里找名为 app 的对象（就是下面造的）
        --reload            ：代码一改就自动重启，开发时用；上线要去掉
        --port 8000         ：监听 8000 端口

【启动后能访问】
    http://127.0.0.1:8000/docs      ← Swagger 自动生成的调试页（重点用这个）
    http://127.0.0.1:8000/redoc     ← ReDoc 版文档
    http://127.0.0.1:8000/api/health ← 健康检查
"""

from pathlib import Path

from fastapi import FastAPI

# FileResponse：直接把一个文件当作响应返回（给前端页面用）
# StaticFiles ：把整个目录当作静态资源挂出去（给 vue.js / 图片 / css 用）
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine
from .routers import auth, cases, environments, projects
from .routers.auth import ensure_default_admin

# 前端静态文件目录。
# 用 __file__ 定位而不是写死 "app/static"，是为了无论从哪个工作目录启动都能找到。
STATIC_DIR = Path(__file__).resolve().parent / "static"

# ========== 1. 建表 ==========
# create_all 会读取 Base.metadata 里登记的所有表（Project、Case），
# 对每张表执行 CREATE TABLE IF NOT EXISTS。
#
# 关键点：它只建"不存在的表"，已存在的表不会动，更不会删数据。
# 所以可以放心每次启动都跑一次。
#
# 局限：它不会改已有表的结构（比如给 cases 加一列，重启后这列不会自动出现）。
# 后面第 2 阶段加 executions 表时它是新建表，没问题；
# 但如果是给旧表加字段，就要用 Alembic 做迁移，或者删库重建（开发期最简单）。
Base.metadata.create_all(bind=engine)

# ========== 1.5 保证有一个能登录的账号 ==========
# 加了鉴权之后，users 表为空就等于"谁也进不去"。这里在启动时兜一层：
# 没有用户就建一个默认管理员（admin / admin123，可用环境变量改密码）。
#
# 这个函数是幂等的：已经有用户就直接返回，重复启动不会报错、也不会重复建。
# 为什么放在 create_all 之后：users 表必须先存在。
ensure_default_admin()

# ========== 2. 创建应用 ==========
# 这三个参数都会显示在 /docs 页面顶部：
#   title       ：大标题
#   description ：说明文字，支持 Markdown
#   version     ：版本号，方便看当前跑的是哪一版
app = FastAPI(
    title="CaseHub 自动化用例管理平台",
    description="把接口测试用例管起来，后续接入执行引擎。",
    version="0.1.0",
)

# ========== 3. 挂 CORS 中间件 ==========
# 中间件 = 每个请求进出时都要经过的一层处理，类似"门禁"。
#
# 四个参数的含义：
#   allow_origins     ：允许哪些来源访问。* = 全部（本地开发图省事）
#   allow_credentials ：允许携带 Cookie。注意生产环境 allow_origins 不能是 *，
#                       否则浏览器会拒绝（这是浏览器的安全规定）
#   allow_methods     ：允许的 HTTP 方法。* = GET/POST/PUT/DELETE 都行
#   allow_headers     ：允许的请求头。* = 全部
#
# 上线前一定要把 * 换成真实的前端域名，否则等于对全网开放。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ========== 4. 注册路由 ==========
# include_router 把子路由里的接口全部挂到 app 上。
# 挂完之后，projects.py 里的 @router.get("") 就变成 app 的 GET /api/projects。
#
# 注意路由顺序：FastAPI 按注册顺序匹配路径。
# 如果以后有 /api/cases/stats 这种固定路径，要写在 /api/cases/{case_id} 之前，
# 否则 "stats" 会被当成 case_id 去解析，直接 422。
#
# 顺序上把 auth 放第一个：登录接口是公开的，其余三组都要求登录。
# 虽然现在的路径没有重叠、顺序还无所谓，但养成"公开路由在前"的习惯更安全。
app.include_router(auth.router)
app.include_router(projects.router)
app.include_router(cases.router)
app.include_router(environments.router)

# ========== 前端页面 ==========
# mount 把 /static 前缀下的请求交给静态文件服务处理，
# 所以 /static/vue.global.prod.js 会被当成文件直接返回。
# 注意 mount 只匹配 /static 开头，不会影响 /api 下的任何路由。
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    """根路径返回前端页面。include_in_schema=False 让 /docs 里不显示这个接口。"""
    return FileResponse(STATIC_DIR / "index.html")


# ========== 5. 健康检查 ==========
# 这是直接挂在 app 上的单条接口（不用 APIRouter，因为只有一条）。
# 用途：部署后探活、监控系统定时 ping，返回 200 就说明服务活着。
#
# tags=["系统"] 让它在 /docs 里单独归到"系统"分组。
# 返回的 service 字段方便确认"这个端口上跑的确实是 casehub"，
# 避免端口被别的服务占用时误判。
@app.get("/api/health", tags=["系统"], summary="健康检查")
def health():
    return {"status": "ok", "service": "casehub"}
