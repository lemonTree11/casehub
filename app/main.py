"""应用入口。

启动方式：
    .venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000

启动后打开：
    http://127.0.0.1:8000/docs     ← 自动生成的接口调试页面
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine
from .routers import cases, projects

# 建表：已存在则跳过，不会删数据
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="CaseHub 自动化用例管理平台",
    description="把接口测试用例管起来，后续接入执行引擎。",
    version="0.1.0",
)

# 允许前端跨域访问（本地开发用 *，上线后要收紧）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(projects.router)
app.include_router(cases.router)


@app.get("/api/health", tags=["系统"], summary="健康检查")
def health():
    return {"status": "ok", "service": "casehub"}
