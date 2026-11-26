"""数据库连接与会话管理。

这一层只做三件事：
1. 建立到 SQLite 的连接（一个文件就是一个数据库）
2. 提供 Session 工厂，每次请求拿一个新会话
3. 定义 Base，所有表模型都从它继承
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

# SQLite 数据库文件放在项目根目录下，方便备份和查看
DATABASE_URL = "sqlite:///./casehub.db"

# check_same_thread=False：SQLite 默认禁止跨线程使用同一连接，
# 而 FastAPI 是多线程处理请求的，所以必须关掉这个限制。
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""
    pass


def get_db():
    """FastAPI 依赖注入用：每个请求拿一个 Session，请求结束自动关闭。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
