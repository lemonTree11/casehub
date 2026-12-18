"""
migrations/env.py —— Alembic 的运行环境。

这个文件只回答两个问题：
    1. 连哪个数据库？
    2. 拿哪份"理想的表结构"去和数据库里实际的表结构做比对？

【为什么不能直接用 alembic init 生成的默认版本】
    默认版本从 alembic.ini 里读 sqlalchemy.url，而这个项目把数据库地址
    放在 app/database.py（还允许用环境变量覆盖）。两边各配一份，
    迟早出现"应用连 casehub.db、迁移去改另一个库"的事故。
    所以这里改成：**直接从 app.database 拿**，保证只有一个真相来源。

【target_metadata 是什么】
    它是"代码里声明的表结构"—— 也就是 models.py 里那五个类。
    `alembic revision --autogenerate` 做的事就是：
        读 target_metadata 里的定义  ←→  读数据库里实际的表
        把两者的差写成升级/降级脚本
    所以**必须先把 models 导入进来**，否则 Base.metadata 是空的，
    autogenerate 会以为"数据库里所有表都是多余的"，生成一堆 drop_table。
    这是新手最容易踩、后果最吓人的一个坑。
"""

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# ============================================================
# 一、让 Python 找得到 app 包
# ============================================================
# alembic 命令的当前目录一般就是项目根，正常情况下能直接 import app。
# 但从其他目录执行（比如 IDE 里配了不同的工作目录）就会 ModuleNotFoundError，
# 所以这里显式把项目根塞进 sys.path —— 一行代码换省心。
ROOT = Path(__file__).resolve().parents[1]     # env.py 在 migrations/ 下，上一层是项目根
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.database import DATABASE_URL, Base  # noqa: E402
from app import models  # noqa: E402,F401  ← 这行看着没用，实际是整个文件的前提

# ============================================================
# 二、读配置
# ============================================================
config = context.config

if config.config_file_name is not None:
    # 显式指定 utf-8。
    # 【为什么必须写】alembic.ini 里有………（见 alembic.ini 顶部英文说明）
    # Windows 的默认 locale 是 GBK，fileConfig 不指定编码时会用 locale 去读，
    # 直接抛 UnicodeDecodeError —— 而且报错发生在"读配置"这一步，
    # 看不出跟编码有关，很容易卡住。
    #
    # disable_existing_loggers=False：
    #   这个参数默认是 True，会把"当前已经存在的 logger"全部禁用掉。
    #   平时用命令行跑 alembic 无所谓（进程马上就退出），
    #   但本项目的 app/main.py 会在启动时调用 alembic 的 stamp，
    #   那时 uvicorn 的 logger 已经建好了，一禁就再也看不到访问日志和报错日志。
    #   改成 False，只在已有的 logger 上叠加配置，不清空它们。
    fileConfig(config.config_file_name, encoding="utf-8", disable_existing_loggers=False)

# 把真实地址塞进配置，覆盖 alembic.ini 里的空值。
#
# 为什么要 replace("%", "%%")：
#   alembic.ini 是 configparser 格式，其中 % 是"插值占位符"。
#   如果连接串里带了 %（比如 MySQL 密码含 %，或 URL 编码的字符），
#   不转义就会报 InterpolationSyntaxError。SQLite 路径一般没有 %，
#   但一行转义能永久免疫这个问题。
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))

# 代码里的"理想结构"：models.py 那五个表
target_metadata = Base.metadata

# 【为什么干脆全局关掉 compare_server_default（2026-12 换 MySQL 时改的）】
#   这个开关本意是"发现模型里的默认值和库里的默认值不一致，就生成迁移"。
#   听起来很美好，实际在两个库上都只会制造噪音：
#     SQLite：没有完整的默认值反射，读回来的是建表语句原始文本，
#             模型写 server_default=""，库里读回来是 ('')，字面不等 → 假差异
#     MySQL ：类型虽然准确，但字符串默认值同样对不上字面量 ——
#             模型是 DefaultClause('')（Python 字符串），反射回来是
#             DefaultClause(TextClause(''))（SQL 文本），于是 alembic check
#             永远报 executions.env_name / username 两条 modify_default。
#   假差异比"漏掉真差异"更麻烦：它会让 CI 里的 alembic check 长期是红的，
#   红久了大家就开始无视它，那这道检查就彻底废了。
#   代价是：以后真改了某个字段的 server_default，autogenerate 不会自动给你写迁移，
#   要手工补。这个代价可以接受 —— 我们本来也不会随手改默认值。
#   字段类型（compare_type）照旧开着，那个判断在两个库上都可靠。


# ============================================================
# 三、离线模式：不连库，只把 SQL 打印出来
# ============================================================
# 用途：手里只有 SQL 脚本、没有库权限时（比如让 DBA 审核），
# 用 alembic upgrade head --sql 生成一份可人工检查的 SQL。
def run_migrations_offline() -> None:
    """
    离线模式：不连数据库，只把要执行的 SQL 打印到屏幕上。

    什么时候用：
        `alembic upgrade head --sql > migrate.sql` —— 拿到一段可以直接交给人审的 SQL，
        或者在"没有库权限、只能把脚本交给 DBA"的环境里用。
    和在线模式的区别只有两点：
        1. 不需要真实连接（context 只拿 url）
        2. literal_binds=True —— 参数直接写进 SQL 文本，而不是 %(name)s 占位符
    """
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,          # 把参数直接写进 SQL，而不是用占位符
        dialect_opts={"paramstyle": "named"},
        compare_type=True,           # 字段类型变化也纳入比对
    )
    with context.begin_transaction():
        context.run_migrations()


# ============================================================
# 四、在线模式：真连库，边比对边执行（日常用的就是这个）
# ============================================================
def run_migrations_online() -> None:
    """
    在线模式：真的连上数据库跑迁移（alembic upgrade / downgrade / check 都走这里）。

    为什么用 NullPool：
        迁移是一次性任务，跑完就退出。用连接池的话，进程结束时池里还挂着连接，
        SQLite 上会表现为"文件被锁住删不掉"，MySQL 上表现为几个空闲连接要等超时。
    为什么 render_as_batch=True：
        SQLite 不支持 ALTER COLUMN，Alembic 只能用"建新表→拷数据→换名"来模拟；
        MySQL 上这部分不会触发，留着没有副作用。
    """
    # 借用 alembic.ini 里的 [alembic] 段建引擎，地址已被上面替换成真实地址
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,     # 迁移是一次性任务，不需要连接池
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # compare_type：字段类型变了要能发现（两个库上都准，保留）
            # compare_server_default：关掉，原因见上面那段长注释
            compare_type=True,
            compare_server_default=False,
            # render_as_batch：SQLite 不支持 ALTER COLUMN，
            #   开启后 Alembic 会用"建临时表→拷数据→改名"的方式模拟改列。
            #   对 MySQL 无副作用，所以一直开着即可。
            render_as_batch=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
