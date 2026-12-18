"""
【这个文件是干什么的】数据表模型（ORM 层）—— 定义"数据库里有哪些表、每个表有哪些列"。

这里用的是 SQLAlchemy 2.0 的"声明式"写法：一个 Python 类 = 一张表，
一个类属性 = 一个列。建表、查询、增删改都由 SQLAlchemy 自动翻译成 SQL，
你不需要手写 CREATE TABLE / SELECT。

目前五张表：
    projects     —— 被测项目，一个项目下面挂多条用例
    cases        —— 接口测试用例（怎么发请求 + 期望什么结果）
    executions   —— 每一次执行的记录（一条用例会被跑很多次，历史要留着）
    environments —— 执行环境（根域名 + 公共请求头），让同一批用例能切环境跑
    users        —— 登录账号（用户名 + 密码哈希），用于接口鉴权

表与表的关系：
    projects  1 ── N  cases        （删项目连带删用例）
    cases     1 ── N  executions   （删用例连带删执行历史）
    executions 和 environments 之间**没有外键**，只存 env_id 和 env_name 的副本。
        这是刻意的：环境后来被改名或删掉，历史记录里仍要能看到"当时用的是哪个环境"。

设计上的两个选择（很重要，后面会反复遇到）：
    1. headers / body 用 Text 存 JSON 字符串，不做结构化拆分。
       因为不同接口的请求体结构千差万别，硬套一个结构会被限死。
       代价是查询时不能按 JSON 内部字段过滤，但这个平台不需要。
    2. expected_body 存的是"期望响应里包含的关键片段"，
       不是完整响应体。断言时用"包含"判断，比全等更实用。
"""

from datetime import datetime

# SQLAlchemy 的列类型和工具函数：
#   DateTime     ：日期时间列
#   ForeignKey   ：外键约束
#   Integer      ：整数列
#   String(n)    ：变长字符串，n 是最大长度
#   Text         ：长文本，不限制长度
#   func         ：SQL 函数入口，func.now() 会被翻译成数据库的 NOW()
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func

# Mapped        ：类型标注，声明"这一列在 Python 里是什么类型"
# mapped_column ：真正定义列的地方（替代老版本的 Column）
# relationship  ：定义表与表之间的关系（不是列，是逻辑关联）
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base   # 继承 Base，才能被登记为一张表


# ============================================================
# 表 1：projects（被测项目）
# ============================================================
class Project(Base):
    """
    一条 Project 记录 = 一个被测系统，比如"用户中心"、"订单服务"。
    它的作用是给用例分组：查用例时可以按项目筛。
    """

    # __tablename__ 是固定写法，指定数据库里真实的表名。
    # 不写的话 SQLAlchemy 会用类名小写（project），容易和复数习惯不一致。
    __tablename__ = "projects"

    # ---- 主键 ----
    # Mapped[int]        ：Python 侧类型是 int
    # mapped_column(...)：数据库侧的列定义
    # primary_key=True   ：主键
    # autoincrement=True ：自增（SQLite/MySQL 都支持），插入时不传 id 会自动填 1,2,3...
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ---- 名称 ----
    # unique=True ：数据库层面保证不重名（业务层 routers 里还会再查一次，给友好报错）
    # index=True  ：建索引，按名称查询更快
    # comment     ：列注释，会写进建表语句，用 DBeaver 看表结构时能看到
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True, comment="项目名称")

    # ---- 描述 ----
    # default="" 是 Python 层默认值：不传时 SQLAlchemy 自动填 ""
    description: Mapped[str] = mapped_column(Text, default="", comment="项目描述")

    # ---- 创建时间 ----
    # server_default=func.now() 是数据库层默认值：
    # 由数据库在插入时计算当前时间，而不是 Python 算。
    # 好处是时区以数据库为准，且插入语句里不用带这个字段。
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # ---- 一对多关系（逻辑层面，不是数据库列）----
    # 一个 Project 对应多条 Case。
    # back_populates="project" 表示：Case 类里也有一个叫 project 的属性指向回来，
    # 两边通过这个名字配对，SQLAlchemy 才能双向导航（project.cases / case.project）。
    # cascade="all, delete-orphan"：
    #   删项目时，自动把它下面的用例一起删掉（delete-orphan = 失去父对象的孤儿也删）。
    #   不加这句的话，删项目会因为外键约束失败，或者留下脏数据。
    cases: Mapped[list["Case"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


# ============================================================
# 表 2：cases（接口测试用例）
# ============================================================
class Case(Base):
    """
    一条 Case 记录 = 一个接口测试用例，包含"怎么发请求"和"期望什么结果"。
    执行引擎（第 2 阶段）就是读这条记录，照着发一次真实请求。
    """

    __tablename__ = "cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ---- 外键：属于哪个项目 ----
    # ForeignKey("projects.id") 在数据库层建立约束：
    #   插入时如果 project_id 在 projects 表里不存在，数据库直接拒绝。
    # index=True 让"按项目筛用例"这个高频查询走索引。
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)

    # ---- 用例基本信息 ----
    title: Mapped[str] = mapped_column(String(200), index=True, comment="用例标题")
    description: Mapped[str] = mapped_column(Text, default="", comment="用例说明")

    # ---- 请求定义 ----
    # method 只存字符串，不限制取值（业务层要校验的话在 schema 里加约束）
    method: Mapped[str] = mapped_column(String(10), default="GET")

    # url 支持 {base_url} 占位符，执行时替换成环境里的真实域名
    # 这样做的好处：同一批用例可以在测试/预发/生产之间切换，不用逐条改
    url: Mapped[str] = mapped_column(String(500), comment="请求地址，支持 {base_url} 占位")

    # headers 存 JSON 字符串，比如 {"Content-Type": "application/json"}
    # 默认 "{}" 而不是空字符串，执行时 json.loads 不会炸
    headers: Mapped[str] = mapped_column(Text, default="{}", comment="请求头 JSON")

    body: Mapped[str] = mapped_column(Text, default="", comment="请求体")

    # ---- 期望结果（断言依据）----
    # 执行后拿到的 status_code 要和这个比对
    expected_status: Mapped[int] = mapped_column(Integer, default=200)
    # 响应文本里要包含这段内容才算通过；留空表示"不校验响应体"
    expected_body: Mapped[str] = mapped_column(Text, default="", comment="期望响应包含的关键片段")

    # ---- 优先级 ----
    # P0 冒烟必跑 / P1 核心 / P2 一般 / P3 边缘
    priority: Mapped[str] = mapped_column(String(10), default="P2", comment="P0/P1/P2/P3")

    # ---- 时间戳 ----
    # created_at：只在插入时由数据库赋值，之后不变
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # updated_at：两个默认值的组合
    #   server_default=func.now() —— 插入时给初值
    #   onupdate=func.now()       —— 每次 UPDATE 时自动刷新为当前时间
    # 有了它，你改用例后不用手动更新"修改时间"
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # ---- 反向关系 ----
    # 和 Project.cases 配对，构成双向导航：case.project 能拿到所属项目对象
    project: Mapped["Project"] = relationship(back_populates="cases")

    # ---- 执行记录（一对多）----
    # 一条用例可以被执行很多次，每次都留一条 Execution。
    # cascade="all, delete-orphan"：删用例时连带删掉它的执行历史。
    # 不配的话，删用例会因为 executions 的外键约束直接报错。
    executions: Mapped[list["Execution"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )


# ============================================================
# 表 3：executions（执行记录）
# ============================================================
class Execution(Base):
    """
    一条 Execution = 某条用例的"一次执行结果"。

    用例回答"要测什么"，执行记录回答"这次测出来怎么样"。
    两者分开存的原因：
        - 一条用例会被反复执行，历史要留着，才能看出"是不是刚改完就挂了"
        - 执行结果字段多（耗时、实际状态码、响应预览），塞进 cases 表会把表撑胖
    """

    __tablename__ = "executions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 外键指向用例。index=True 让"查某条用例的历史"走索引 ——
    # 这是 executions 表最高频的查询，值这个索引。
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), index=True)

    # ---- 这次用的是哪个环境 ----
    # env_id 允许空：没配环境、或用例写的是完整地址时，都是 NULL
    env_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # env_name 是冗余副本：环境事后被改名或删除，历史记录里仍能看到当时的名字
    #
    # default=""        —— Python 侧默认值：通过 ORM 插入且没给值时用它
    # server_default="" —— SQL 层默认值（表定义里写 DEFAULT ''）
    #
    # 【为什么两个都要写】
    #   这两者不是一回事。default 只在 SQLAlchemy 构造 INSERT 时生效，
    #   绕过 ORM 直接写 SQL 时完全不参与；server_default 才是建表语句里的 DEFAULT。
    #   这张表当初是手工 ALTER TABLE 加的 env_name 列，NOT NULL 必须有默认值才能
    #   给已有行填上，于是库里有了 DEFAULT ''，而模型里只写了 default。
    #   结果 alembic check 一直报"库比模型多一个默认值"，两边结构对不上。
    #   补上 server_default 之后，模型、baseline 迁移、实际库三者才真正一致。
    env_name: Mapped[str] = mapped_column(String(100), default="", server_default="")

    # ---- 结论 ----
    # Boolean 在 SQLite 里实际存 0/1，读出来自动转 True/False
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    # 判定理由：通过时是"全部断言通过"，失败时是具体差异
    reason: Mapped[str] = mapped_column(Text, default="")

    # ---- 关键数字 ----
    expected_status: Mapped[int] = mapped_column(Integer, default=200)
    # 网络层直接失败（连不上）时没有状态码，所以必须允许 NULL
    actual_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)

    # ---- 响应预览 ----
    # runner 已截断到 2000 字，这里只做存档，不存完整响应
    response_body: Mapped[str] = mapped_column(Text, default="")

    # ---- 异常信息 ----
    # 正常为 NULL；异常时存类名，如 "ConnectError" / "TimeoutException"
    error: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # ---- 谁跑的 ----
    # 【为什么存 id + 名字两份，而且都不设外键】
    #   和上面的 env_id / env_name 是同一套理由：
    #     1. 名字是"当时那一刻"的快照。用户以后改了名，历史记录仍显示当时的名字，
    #        不会被"篡改历史"
    #     2. 不设外键，是为了让"删用户"不会因为历史记录里还有引用而被阻挡，
    #        也不会连带删掉执行历史
    #   代价是可能存了一个已经不存在的 user_id —— 这正是"历史"该有的样子。
    #
    # 【为什么允许 NULL】
    #   加这一列之前的历史记录没有操作人，硬填一个假值反而是造假。
    #   老数据的 user_id 就是 None，前端显示成"—"（未记录）。
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # index=True 的理由：以后"看某个人跑了哪些用例"会是一个常见查询
    username: Mapped[str] = mapped_column(String(50), default="", server_default="")

    # ---- 执行时间 ----
    # 由数据库在插入时填当前时间，程序不用管
    executed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # ---- 反向关系 ----
    case: Mapped["Case"] = relationship(back_populates="executions")


# ============================================================
# 表 4：environments（执行环境）
# ============================================================
class Environment(Base):
    """
    一个 Environment = 一套"根地址 + 公共请求头"。

    它解决的是这个问题：
        用例里只写 /login（相对路径），域名由环境提供。
        测试环境是 http://test.xxx.com，生产是 https://api.xxx.com，
        同一条用例切环境就能跑，不用逐条改用例的 url。

    is_default 标记"不指名时用哪个"：
        执行接口不传 env_id 时，自动取 is_default=True 的那一个。
    """

    __tablename__ = "environments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True, comment="环境名称")

    # 只存"根地址"，不带路径。执行时和用例的 /login 拼起来：
    #   http://test.xxx.com  +  /login  →  http://test.xxx.com/login
    base_url: Mapped[str] = mapped_column(String(300), comment="环境根地址")

    # 公共请求头：这套环境下所有请求都要带的头（比如 Authorization）。
    # 用例自己的 headers 优先级更高，会覆盖这里的同名头。
    headers: Mapped[str] = mapped_column(Text, default="{}", comment="公共请求头 JSON")

    # 是否默认环境。全系统只允许一个 True，由接口层保证
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ============================================================
# 表 5：users（登录账号）
# ============================================================
class User(Base):
    """
    系统用户，用来做接口鉴权。

    【最关键的一条：绝不存明文密码】
        数据库里存的是 password_hash，不是 password。
        bcrypt 算出来的哈希长这样：
            $2b$12$KIXQ...（60 个字符，前 4 位是算法和代价因子）

        为什么这一条如此重要：
            很多人（包括很多公司）的数据库被拖走时，用户密码是明文的，
            攻击者拿去撞库，一个人的密码能登进他的邮箱、网银。
            如果存的是 bcrypt 哈希，即使库被拖走，攻击者也几乎不可能还原出原文。

        bcrypt 为什么不用怕"被暴力猜"：
            它故意设计得很慢（默认代价因子 12，一次哈希约 0.2 秒），
            而且每次哈希都掺入随机盐（salt）。
            于是：
              1. 想穷举字典？每一次尝试都要 0.2 秒，跑不动
              2. 想用彩虹表（预先算好的哈希表）？盐让同一个密码每次结果都不同，表就废了
              3. 两个用户密码相同？哈希也不同，看不出来

    【bcrypt 有一个 72 字节硬限制】
        超过 72 字节的部分会被静默忽略。
        所以 schemas 里把密码长度卡在 72 以内，
        否则"密码很长很安全"会变成"后 40 位根本没参与计算"，是虚假的安全感。
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # unique + index：用户名不允许重复，且登录时要按用户名查，加索引更快
    username: Mapped[str] = mapped_column(
        String(50), unique=True, index=True, comment="登录用户名"
    )

    # 存哈希，不存明文。长度给 255 是留足余量（bcrypt 输出固定 60 字符，
    # 将来换 argon2 之类的算法会更长）
    password_hash: Mapped[str] = mapped_column(
        String(255), comment="bcrypt 密码哈希，绝不存明文"
    )

    # 是否启用。留这个字段是为了将来"停用账号但不删除"——
    # 删用户会让历史操作记录失去归属，停用更合适。
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
