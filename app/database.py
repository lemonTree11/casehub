"""
【这个文件是干什么的】数据库连接与会话管理 —— 整个项目"通向数据库"的唯一通道。

为什么单独抽一个文件？
    所有表模型（models.py）、所有接口（routers/*.py）都要连数据库。
    如果每个文件各自建连接，就会出现连接散乱、改配置要改一堆地方的问题。
    所以把"怎么连数据库"集中在这里，别处只 import 现成的对象。

这一层只做三件事：
    1. engine        —— 建立到 SQLite 的物理连接（连接池），长期存在
    2. SessionLocal  —— 会话工厂，每次请求开一个"工作会话"
    3. Base          —— 所有表模型的父类，用来收集表结构

【先建立三个印象，后面就好懂了】
    engine   ≈ 公司总机     —— 负责真正和数据库通信，全局只建一个
    Session  ≈ 一次通话     —— 你要办事就通过它，办完挂断
    Base     ≈ 户口登记簿   —— 所有"表"都登记在它名下，最后一起建表
"""

# os                ：读环境变量，用来让"数据库地址"可以被外部临时改掉（见下面说明）
# create_engine     ：创建数据库引擎（连接池）
# DeclarativeBase   ：SQLAlchemy 2.0 推荐的声明式基类
# sessionmaker      ：会话工厂，用来批量生产 Session 对象
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

# ========== 1. 数据库地址 ==========
# 连接串格式：方言+驱动://用户名:密码@主机:端口/库名
# 这里是 SQLite，所以只有"文件路径"，没有账号密码
# ./ 表示"相对于启动程序时的当前目录"，也就是项目根目录
# 最终会生成 D:\projects\casehub\casehub.db（一个文件就是一个完整的库）
#
# 想换成 MySQL 时，只需要改这一行 + 装 pymysql，其它代码一个字都不用动：
#   DATABASE_URL = "mysql+pymysql://root:root123456@127.0.0.1:3306/casehub?charset=utf8mb4"
#
# 【为什么写成 os.environ.get(...) 而不是直接写死】
# 写死的话，跑自动化测试时测试数据会直接写进上面的 casehub.db，
# 把你手工造的演示数据冲掉（这叫"测试污染"）。
# 改成"先看环境变量 CASEHUB_DATABASE_URL，没有就用默认值"之后：
#   - 平时启动服务：不设环境变量 → 还是老老实实用 casehub.db，行为完全不变
#   - 跑 pytest    ：tests/conftest.py 会在导入本文件前先设好环境变量，
#                    指到一个临时目录里的 test.db，跑完删掉，生产库一根毛都不动
# 这是真实项目里最常用的隔离手法（配置外置），比改代码安全得多。
DATABASE_URL = os.environ.get("CASEHUB_DATABASE_URL", "sqlite:///./casehub.db")

# ========== 2. 创建引擎 ==========
# create_engine 是"惰性"的：此刻并不会真的连库，
# 等第一次执行 SQL 时才建立物理连接，之后复用（连接池）
#
# 【两种数据库的差异，用一个 if 吃掉】
#   SQLite：必须传 connect_args={"check_same_thread": False}。
#     它默认禁止"同一个连接被多个线程使用"，而 FastAPI 处理请求是多线程的，
#     不加会报 "SQLite objects created in a thread can only be used in that same thread"
#   MySQL：没有这个限制，硬传这个参数反而会让驱动报"不认识的参数"。
#     它的问题是"连接放久了会被服务端掐掉"，所以改用 pool_pre_ping=True
#     （取连接前先 ping 一下，断了自动重连）。
#
# 这样写成判断之后，将来真的换 MySQL 只改 CASEHUB_DATABASE_URL，
# 这个文件一个字都不用动 —— 也就是原注释里承诺的"只改一行"。
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)

# ========== 3. 会话工厂 ==========
# SessionLocal 是一个"类"，调用它 SessionLocal() 才产出一个 Session 对象。
# 每个请求拿一个独立的 Session，互不干扰。
#
#   autoflush=False ：不自动把内存改动刷进数据库，等 commit 时统一提交，行为更可控
#   autocommit=False：不自动提交事务，必须显式 db.commit()，出错时还能 rollback
#
# 这两个都设成 False，是 FastAPI 社区的标准做法。
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


# ========== 4. 模型基类 ==========
class Base(DeclarativeBase):
    """
    所有表模型（Project、Case……）都继承它。
    一旦继承，SQLAlchemy 就知道"这是一个表"，并把它登记到 Base.metadata 里。
    main.py 中的 Base.metadata.create_all(bind=engine) 就是靠这本"登记簿"
    一次性把所有表建出来。
    """
    pass


# ========== 5. 依赖注入函数 ==========
def get_db():
    """
    FastAPI 的依赖注入（Dependency Injection）用法。

    接口里写 db: Session = Depends(get_db) 之后：
        请求进来  → FastAPI 自动调用本函数，把产出的 db 塞进参数
        请求处理完 → 自动执行 finally，关闭会话
    你不用手动 open/close，也不会忘记关。

    为什么用 yield 而不是 return？
        yield 让这个函数变成"生成器"，形成三段式：
            yield 之前  = 请求开始前的准备（开会话）
            yield 的值  = 交给接口函数使用的对象
            yield 之后  = 请求结束后的收尾（finally 里关会话）
        这是 FastAPI 官方推荐写法，保证无论成功还是抛异常都会关闭连接。
    """
    db = SessionLocal()   # 开一个会话
    try:
        yield db          # 把会话交给接口函数使用
    finally:
        db.close()        # 请求结束，无论成败都关闭
