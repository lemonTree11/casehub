"""
【这个文件是干什么的】应用入口 —— 把所有零件装配成一个能跑的服务。

它是整个项目的"总装车间"，依次做四件事：
    1. 建表        ：让数据库里存在 projects / cases 这两张表
    2. 造 app      ：创建 FastAPI 应用对象，设标题、描述、版本
    3. 装中间件    ：加 CORS，让前端能跨域调接口
    4. 挂路由      ：把 projects / cases 两组接口注册进来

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

from fastapi import FastAPI

# CORSMiddleware：跨域中间件。
# 浏览器有"同源策略"，前端在 5173 端口、后端在 8000 端口，
# 不加这个中间件，浏览器会拦掉请求并提示 CORS 错误。
from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine
from .routers import cases, environments, projects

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
app.include_router(projects.router)
app.include_router(cases.router)
app.include_router(environments.router)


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
