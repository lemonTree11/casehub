"""
【这个文件是干什么的】请求/响应模型（Pydantic 层）—— 定义"接口的输入输出长什么样"。

和 models.py 的关系（非常关键，别混）：
    models.py   → 数据库里怎么存（表结构、列类型、约束）
    schemas.py  → 接口上怎么传（请求收什么、响应给什么、怎么校验）

为什么要分成两套？因为它们的关注点不同：
    数据库可能改成加一列 result、改个列名，但接口契约不应该跟着变；
    接口可能要求 body 必须是合法 JSON，但数据库里只是存字符串。
    两者解耦，改一边不会把另一边带崩。

每种实体都配三套模型（这是常见套路）：
    xxxCreate  —— 新建时用，必填字段是必填
    xxxUpdate  —— 更新时用，所有字段可选（PATCH 只改传了的字段）
    xxxOut     —— 返回时用，决定响应 JSON 里有哪些字段

Pydantic 帮你做的事：
    1. 自动类型校验：传 "abc" 给 int 字段，直接 422 报错，不会进到业务代码
    2. 自动转 JSON：datetime 会转成 ISO 字符串
    3. 自动生成文档：/docs 里的请求体示例、字段说明就是从这里读的
"""

from datetime import datetime

# Generic / TypeVar：用来写"泛型模型"，也就是一个容器装什么类型都行，
#   具体类型在用的地方再指定（Page[ProjectOut] 表示"装项目的那种页"）
from typing import Generic, TypeVar

# BaseModel        ：所有模型的父类
# ConfigDict       ：模型配置（v2 写法，替代 v1 的 class Config）
# Field            ：给字段加约束和说明，参数会显示在 /docs 上
from pydantic import BaseModel, ConfigDict, Field

# T 是个"占位类型"，本身没有任何含义。
# 它的作用是让 Page 能写成"Page[任意模型]"，
# 真正用到时（比如 Page[CaseOut]）T 才被替换成具体类型。
T = TypeVar("T")


# ============================================================
# 通用：分页容器（不是某个实体专用，所有列表接口共用）
# ============================================================
class Page(BaseModel, Generic[T]):
    """
    所有分页列表接口的统一返回结构。

    【为什么不直接返回数组】
        老版本 GET /api/cases 返回的是 [用例1, 用例2, ...]。
        要分页就必须知道"总共多少条"，而数组本身装不下这个信息 ——
        前端只能拿到当前这一页，不知道后面还有几页。

        所以把数组包一层，变成：
            { "items": [...], "total": 34, "page": 1, "page_size": 20, "pages": 2 }

    【各字段含义】
        items      当前页的数据（真正的列表内容）
        total      符合条件的**总条数**（不是当前页条数）
        page       当前第几页，从 1 开始
        page_size  每页多少条
        pages      总页数。total=0 时是 0，其它情况是"向上取整"

    【泛型的好处】
        同一个 Page 类，配 ProjectOut 就是项目分页，配 CaseOut 就是用例分页。
        不用为每个实体各写一个 ProjectPage / CasePage / EnvPage。
        在 FastAPI 里写作 response_model=Page[CaseOut]，/docs 也会正确显示字段。
    """

    items: list[T]        # 当前页数据
    total: int            # 总条数
    page: int             # 当前页码（从 1 开始）
    page_size: int        # 每页条数
    pages: int            # 总页数


# ============================================================
# 项目：三套模型
# ============================================================
class ProjectCreate(BaseModel):
    """
    新建项目时的请求体。
    对应接口：POST /api/projects

    Field(...) 里的 ...（三个点）表示"必填，没有默认值"。
    min_length / max_length 会和数据库的 String(100) 对齐，
    避免"接口放过了、数据库插入时报太长"。
    """

    name: str = Field(..., min_length=1, max_length=100, description="项目名称")
    # 有默认值 ""，所以可以不传；不传就用空字符串
    description: str = Field("", description="项目描述")


class ProjectUpdate(BaseModel):
    """
    更新项目时的请求体。
    对应接口：PATCH /api/projects/{id}

    所有字段都是 str | None = None，意思是"可选，不传就是 None"。
    配合 routers 里的 model_dump(exclude_unset=True)，
    就能做到"只改你传了的字段，没传的保持原样"。
    """

    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = None


class ProjectOut(BaseModel):
    """
    返回项目时的响应体。
    对应所有返回项目的接口（列表、详情、新建、更新）。

    model_config = ConfigDict(from_attributes=True) 的作用：
        ORM 对象（models.Project 的实例）不是 dict，属性是 name/created_at 这种。
        from_attributes=True 允许 Pydantic 用"读属性"的方式从对象取值，
        这样接口可以直接 return project（对象），FastAPI 自动转成 JSON。
        没有这一行，就会报 "Input should be a valid dictionary or instance"。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    created_at: datetime   # 输出时自动转成 "2026-11-26T15:30:00" 这种字符串


# ============================================================
# 用例：三套模型
# ============================================================
class CaseCreate(BaseModel):
    """
    新建用例时的请求体。
    对应接口：POST /api/cases

    必填：project_id、title、url
    其余都有默认值，不传就用默认（method=GET、expected_status=200、priority=P2...）
    """

    project_id: int

    title: str = Field(..., min_length=1, max_length=200)
    description: str = ""

    method: str = Field("GET", description="GET/POST/PUT/DELETE/PATCH")
    url: str = Field(..., min_length=1, max_length=500)

    headers: str = "{}"     # 请求头，JSON 字符串
    body: str = ""          # 请求体

    expected_status: int = 200
    expected_body: str = ""

    priority: str = Field("P2", description="P0/P1/P2/P3")


class CaseUpdate(BaseModel):
    """
    更新用例时的请求体，全部可选。
    注意这里没有 project_id —— 不允许把用例挪到别的项目下，
    因为那会牵动"用例归属"的语义，属于要单独设计的功能。
    """

    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    method: str | None = None
    url: str | None = Field(None, min_length=1, max_length=500)
    headers: str | None = None
    body: str | None = None
    expected_status: int | None = None
    expected_body: str | None = None
    priority: str | None = None


class CaseOut(BaseModel):
    """
    返回用例时的响应体。
    字段和数据库列一一对应，前端拿到就能直接渲染。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    description: str
    method: str
    url: str
    headers: str
    body: str
    expected_status: int
    expected_body: str
    priority: str
    created_at: datetime
    updated_at: datetime


# ============================================================
# 执行记录
# ============================================================
class ExecutionOut(BaseModel):
    """
    执行结果的响应体。
    字段和 executions 表一一对应，前端拿到就能显示"过没过、为什么没过、花了多久"。

    actual_status 和 error 都允许为空（None），因为：
        - 连不上服务器时没有状态码（actual_status=None）
        - 正常执行完没有异常（error=None）
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    case_id: int
    env_id: int | None
    env_name: str
    passed: bool
    reason: str
    expected_status: int
    actual_status: int | None
    elapsed_ms: int
    response_body: str
    error: str | None
    executed_at: datetime

    # 谁跑的。user_id 可能是 None —— 加这两列之前的历史记录没有操作人。
    user_id: int | None
    # username 是执行那一刻的名字快照，用户改名后历史不变（和 env_name 同一个思路）
    username: str


# ============================================================
# 执行环境：三套模型（套路和项目/用例完全一样）
# ============================================================
class EnvironmentCreate(BaseModel):
    """新建环境。base_url 必填，因为它是这个环境存在的意义。"""

    name: str = Field(..., min_length=1, max_length=100, description="环境名称")
    base_url: str = Field(..., min_length=1, max_length=300, description="根地址，如 http://127.0.0.1:8000")
    headers: str = Field("{}", description="公共请求头 JSON")
    is_default: bool = Field(False, description="是否设为默认环境")


class EnvironmentUpdate(BaseModel):
    """更新环境，全部可选。"""

    name: str | None = Field(None, min_length=1, max_length=100)
    base_url: str | None = Field(None, min_length=1, max_length=300)
    headers: str | None = None
    is_default: bool | None = None


class EnvironmentOut(BaseModel):
    """环境响应体。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    base_url: str
    headers: str
    is_default: bool
    created_at: datetime


# ============================================================
# 批量执行
# ============================================================
class RunCaseResult(BaseModel):
    """
    批量执行时，单条用例的结果摘要。
    注意这里没带 response_body —— 批量跑时返回完整响应体会让响应包非常大，
    要看细节去 /api/cases/{id}/executions 翻单条记录。
    """

    case_id: int
    title: str
    passed: bool
    actual_status: int | None
    elapsed_ms: int
    error: str | None
    reason: str


class RunSummary(BaseModel):
    """
    一次批量执行的汇总。
    前端拿到这个结构，直接就能渲染"共 12 条，通过 9 条，失败 3 条"的看板。
    """

    project_id: int
    env_id: int | None
    env_name: str
    total: int
    passed: int
    failed: int
    duration_ms: int
    results: list[RunCaseResult]


# ============================================================
# 异步批量执行：任务的"创建回执"和"进度快照"
# ============================================================
# 这两个模型和上面的 RunSummary 不是一回事，别混：
#   RunSummary  —— 同步时代"跑完之后的全部结果"，一次给全
#   RunCreated  —— 任务刚登记时返回的凭证，只有 id 和总数
#   RunStatus   —— 轮询时每次返回的进度快照，会变很多次
class RunCreated(BaseModel):
    """
    提交批量执行后立刻返回的东西。

    【为什么只回这么点】
        异步的意义就是"不等"。这时候一条用例都还没跑，
        passed / failed 必然是 0，返回它们只会让人误以为"跑完了 0 条"。
        真正有用的信息只有 run_id —— 拿着它去查进度。
    """

    run_id: str
    status: str          # 刚创建时固定是 "pending"
    total: int           # 一共要跑多少条（登记时定死，之后不会变）


class RunStatus(BaseModel):
    """
    任务进度快照。前端每 0.8 秒拉一次，直到 status 变成 finished 或 failed。

    【字段为什么这么设计】
        done / total   —— 进度条的分子分母
        passed / failed —— 实时战果，跑的过程中就能看到"已经挂了两条"
        current_case_title —— 正在跑哪条，让等待有具体内容
        error          —— 只在"任务本身炸了"时有值（用例失败不算）
        duration_ms    —— 只在 finished 之后有值

    status 的四个取值：
        pending   刚登记，还没开始（通常只在第一次轮询时看到）
        running   正在跑
        finished  跑完了（**不代表全过**，看 passed / failed）
        failed    任务崩了，看 error
    """

    run_id: str
    project_id: int
    status: str
    total: int
    done: int
    passed: int
    failed: int
    env_id: int | None
    env_name: str
    current_case_title: str | None
    error: str | None
    duration_ms: int | None
    started_at: datetime | None
    finished_at: datetime | None

    # 已跑完的用例明细，按执行顺序追加。
    # 有它，前端跑完之后不用再对每条用例单独发一次"查最近执行"的请求 ——
    # 一次轮询就能把结果表整个拿回来。
    # 跑的过程中它就是"到目前为止跑完的那些"，长度等于 done。
    results: list[RunCaseResult] = []


# ============================================================
# 项目统计
# ============================================================
class TrendPoint(BaseModel):
    """趋势图上的一个点：某一天跑了多少次、过了多少次、通过率多少。"""

    date: str
    total: int
    passed: int
    pass_rate: float


class ProjectStats(BaseModel):
    """
    项目统计。

    两个口径必须分清楚，否则数字会互相矛盾：

        last_pass / last_fail / pass_rate
            → 按"每条用例最近一次执行"算。一条用例不管跑过多少次，
              只按它最后一次的状态计入。得出的通过率代表**当前健康度**。

        trend
            → 按天统计。当天所有执行记录都计入，反映**历史活跃度和稳定性**。

    所以可能出现"当前通过率 100%，但昨天只有 50%"的情况 —— 不是矛盾，
    而是说明昨天挂了、今天修好了。
    """

    project_id: int
    total_cases: int
    never_run: int
    last_pass: int
    last_fail: int
    pass_rate: float
    priority_breakdown: dict[str, int]
    trend: list[TrendPoint]


# ============================================================
# 认证（登录 / 当前用户）
# ============================================================
class LoginRequest(BaseModel):
    """
    登录请求体。

    【为什么不用 OAuth2 那种表单格式】
        OAuth2 规范要求 username/password 用 form-urlencoded 提交。
        但前端用 JSON 更顺手（和其他接口一致），
        /docs 里粘贴 token 也照样能调，所以这里用 JSON。
        这是"实用优先"，不是违反规范 —— 我们本来也不是完整的 OAuth2 服务。
    """

    username: str = Field(..., min_length=1, max_length=50, description="用户名")
    # max_length=72 不是随便定的：bcrypt 只处理前 72 字节，
    # 超出的部分会被静默丢弃。卡在这里，用户才知道"密码到底算了几位"。
    password: str = Field(..., min_length=1, max_length=72, description="密码")


class TokenOut(BaseModel):
    """
    登录成功后返回的令牌。

    access_token 是一串 JWT，前端要存起来，之后每个请求都放在
        Authorization: Bearer <access_token>
    里带回来。

    token_type 固定为 "bearer"，这是 OAuth2 配套的约定写法，
    前端据此决定请求头的前缀。expires_in 是有效期秒数，
    前端可以用它提前提示"登录快过期了"。
    """

    access_token: str
    token_type: str = "bearer"
    expires_in: int                    # 有效期（秒）


class UserOut(BaseModel):
    """
    返回给前端的用户信息。

    【注意这里没有 password_hash】
        这不是疏忽，是刻意的：响应模型就是白名单，
        没列出来的字段绝不会泄露出去。
        即使哪天有人手滑 return 了整个 User 对象，也不会把哈希带出去。

    from_attributes=True 让 Pydantic 能直接读 SQLAlchemy 对象的属性
    （v2 里替代了 v1 的 orm_mode = True）。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    is_active: bool
    created_at: datetime
