"""
【这个文件是干什么的】用例相关接口 —— /api/cases 下的增删改查。

和 projects.py 是同构的，只多了一个"带筛选的列表"。
重点看两处：
    1. 列表接口的三个可选查询参数（project_id / priority / keyword）怎么拼进 SQL
    2. 新建时为什么要先校验 project_id

本文件提供 5 个接口：
    GET    /api/cases                       列表（支持筛选）
    POST   /api/cases                       新建
    GET    /api/cases/{id}                  详情
    PATCH  /api/cases/{id}                  更新
    DELETE /api/cases/{id}                  删除
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Case, Environment, Execution, Project, User
from ..pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, paginate
from ..schemas import CaseCreate, CaseOut, CaseUpdate, ExecutionOut, Page
from ..runner import execute_case as run_case
from ..security import get_current_user

# dependencies=[Depends(get_current_user)]：整个文件的接口都要先登录。
# 认证相关说明见 app/security.py 的 get_current_user 与 projects.py 的路由定义处。
router = APIRouter(
    prefix="/api/cases",
    tags=["用例"],
    dependencies=[Depends(get_current_user)],
)


# ========== 1. 列表（带筛选 + 分页）==========
@router.get("", response_model=Page[CaseOut], summary="用例列表（筛选 + 分页）")
def list_cases(
    # Query(None, description=...) 表示这是一个"查询参数"：
    #   GET /api/cases?project_id=1&priority=P0&keyword=登录&page=2
    # 类型加 | None 表示可以不传；不传就是 None，等于不按这个条件筛。
    # description 会显示在 /docs 的参数说明里。
    project_id: int | None = Query(None, description="按项目筛选"),
    priority: str | None = Query(None, description="按优先级筛选"),
    keyword: str | None = Query(None, description="按标题模糊搜索"),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="每页条数"),
    db: Session = Depends(get_db),
):
    """
    这是"条件拼装 + 分页"的典型写法，顺序很重要：

        第 1 步：构造基础查询 select(Case)
        第 2 步：每满足一个筛选条件，就用 .where(...) 往上叠一层
        第 3 步：排序
        第 4 步：交给 paginate() 去数总数、取当前页

    【分页和筛选必须同时生效】
        paginate() 里的 count 是基于"已拼好 where 的语句"做子查询，
        所以 total 是"筛选后的总条数"，不是全表条数。
        比如项目 1 有 34 条用例、全表共 200 条，
        请求 ?project_id=1 时 total 必须是 34 —— 否则前端会显示 10 页，
        翻到第 2 页却全是空的。
    """
    stmt = select(Case)   # stmt = statement，可变的查询语句对象

    if project_id is not None:
        # 注意判断用 is not None，不用 if project_id：
        # 因为 project_id 可能是 0（虽然本项目 id 从 1 开始，但保持严谨）
        stmt = stmt.where(Case.project_id == project_id)

    if priority:
        # .upper() 让传 "p0" 和 "P0" 都能命中，宽容一点
        stmt = stmt.where(Case.priority == priority.upper())

    if keyword:
        # ilike = 不区分大小写的 LIKE（SQLite/MySQL 都支持）
        # % 是通配符，%关键词% 表示"包含"
        # 这样搜 "登录" 能同时命中 "用户登录接口"、"登录失败密码错误"
        stmt = stmt.where(Case.title.ilike(f"%{keyword}%"))

    # order_by(Case.id.desc())：按 id 倒序，最新建的用例排最前面。
    # 排序一定要在分页之前确定，否则每页的顺序可能是随机的，
    # 翻页时会出现"同一条用例在第 1 页和第 2 页都出现"的经典 bug。
    stmt = stmt.order_by(Case.id.desc())

    return paginate(db, stmt, page, page_size)


# ========== 2. 新建 ==========
@router.post("", response_model=CaseOut, status_code=201, summary="新建用例")
def create_case(payload: CaseCreate, db: Session = Depends(get_db)):
    """
    这里多做了一步外键校验：先确认 project_id 对应的项目存在。
    为什么？数据库层面 ForeignKey 也会拦，但报错是一大串英文，
    对使用者不友好。这里提前查一次，返回清晰的 400 + 中文提示。
    """

    if not db.get(Project, payload.project_id):
        raise HTTPException(status_code=400, detail="所属项目不存在")

    case = Case(**payload.model_dump())
    db.add(case)
    db.commit()
    db.refresh(case)   # 补回自增 id、created_at、updated_at
    return case


# ========== 3. 详情 ==========
@router.get("/{case_id}", response_model=CaseOut, summary="用例详情")
def get_case(case_id: int, db: Session = Depends(get_db)):
    """
    用例详情。

    为什么"详情"和"列表"返回同一个 CaseOut：
        列表里已经有全部字段了，详情没有额外信息。
        分开建两套 schema（列表用精简版、详情用完整版）是列表字段很多、
        详情还要额外拼关联数据时才值得做的事 —— 现在只有五张表，没必要。
    """
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    return case


# ========== 4. 更新 ==========
@router.patch("/{case_id}", response_model=CaseOut, summary="更新用例")
def update_case(case_id: int, payload: CaseUpdate, db: Session = Depends(get_db)):
    """
    局部更新（PATCH 语义）：**只改请求里出现的字段**。

    用 PATCH 而不是 PUT，是因为前端"编辑用例"这个表单经常只提交改过的几个框；
    用 PUT 的语义（整份替换）就意味着没传的字段会被清空 ——
    那是最容易丢数据的一种设计错误。

    实现靠 payload.model_dump(exclude_unset=True)：
    exclude_unset 区分"字段没传"（不在 dict 里）和"传了空值"（值是 None/""），
    前者跳过、后者照写。
    """
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")

    # 只更新请求里带了的字段，其余保持不变（PATCH 语义，同 projects.py）
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(case, field, value)

    db.commit()
    # 这里 refresh 顺便刷新 updated_at：
    # models.py 里配了 onupdate=func.now()，UPDATE 时数据库会写新时间，
    # refresh 才能把新值同步回对象，否则响应里的 updated_at 还是旧值。
    db.refresh(case)
    return case


# ========== 5. 删除 ==========
@router.delete("/{case_id}", status_code=204, summary="删除用例")
def delete_case(case_id: int, db: Session = Depends(get_db)):
    """
    删用例。

    连带删掉它的执行历史 —— 这里没写任何删除子表的代码，靠的是
    models.py 里 Case.executions 上的 cascade="all, delete-orphan"：
    SQLAlchemy 在删父对象时会把子对象一并删掉（ORM 级联，不是数据库外键级联）。

    为什么执行历史敢跟着删：
        executions.case_id 是 NOT NULL + 外键，历史记录脱离用例没有意义；
        而"环境删了历史还要留"才需要副本（env_id + env_name），两者标准不同。
    """
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    db.delete(case)
    db.commit()


# ========== 6. 执行用例 ==========
# 路径比 /api/cases/{case_id} 多一段，FastAPI 按路径段数匹配，
# 不会和上面的详情接口抢路由。
#
# 注意：这里是"同步阻塞"执行 —— 请求期间这个工作线程一直等着被测服务响应。
# 单条跑够用；批量执行走 projects.py 那个异步接口。
@router.post("/{case_id}/execute", response_model=ExecutionOut, summary="执行用例")
def execute_case_api(
    case_id: int,
    # 不传就用默认环境；传了就用指定的那个
    env_id: int | None = Query(None, description="执行环境 id，不传则使用默认环境"),
    db: Session = Depends(get_db),
    # 【为什么要单独声明一次 get_current_user】
    #   router 上的 dependencies=[Depends(get_current_user)] 只负责"拦住没登录的人"，
    #   它拿到 User 对象后并不交给函数 —— 函数里想用这个人是谁，就得自己再声明一次。
    #   FastAPI 有依赖缓存：同一个请求里 get_current_user 只执行一次，
    #   第二次命中缓存，不会重复解 token、重复查库。
    user: User = Depends(get_current_user),
):
    """
    跑一次真实请求，把结果落库，再把结果返回。

    流程：
        1. 查用例，不存在直接 404
        2. 决定用哪个环境（指定的 / 默认的 / 都没有）
        3. 交给执行器（它保证不抛异常，一定返回结果）
        4. 结果连同"用了哪个环境"一起写进 executions
        5. 返回这条执行记录
    """
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")

    # ---- 决定本次执行的环境 ----
    environment: Environment | None = None
    if env_id is not None:
        # 明确指定了，就必须存在。这里不悄悄降级成"没有环境"，
        # 否则用户会以为在用 A 环境，实际什么都没用，很难排查。
        environment = db.get(Environment, env_id)
        if not environment:
            raise HTTPException(status_code=404, detail=f"环境 {env_id} 不存在")
    else:
        # 没指定就取默认环境；一个都没有时保持 None，
        # 此时若用例是相对路径，执行器会如实报"缺协议"
        environment = db.scalar(
            select(Environment).where(Environment.is_default.is_(True))
        )

    # run_case 就是 app/runner.py 里那个 execute_case，起了别名避免和函数名撞车
    outcome = run_case(
        case,
        base_url=environment.base_url if environment else None,
        common_headers=environment.headers if environment else None,
    )

    execution = Execution(
        case_id=case.id,
        env_id=environment.id if environment else None,
        env_name=environment.name if environment else "",
        # 谁跑的：id 用于将来做"按人筛选"，username 是名字快照用于直接显示
        user_id=user.id,
        username=user.username,
        passed=outcome["passed"],
        reason=outcome["reason"],
        expected_status=outcome["expected_status"],
        actual_status=outcome["actual_status"],
        elapsed_ms=outcome["elapsed_ms"],
        response_body=outcome["response_body"],
        error=outcome["error"],
    )
    db.add(execution)
    db.commit()
    db.refresh(execution)   # 补回自增 id 和数据库填的 executed_at
    return execution


# ========== 7. 执行历史 ==========
@router.get("/{case_id}/executions", response_model=list[ExecutionOut], summary="执行历史")
def list_executions(
    case_id: int,
    # limit 带上下限：ge=1 至少 1 条，le=100 最多 100 条。
    # 没有上限的话，一个传 limit=99999 的请求就能把库拖慢。
    limit: int = Query(20, ge=1, le=100, description="最多返回多少条，默认 20"),
    db: Session = Depends(get_db),
):
    """查某条用例的执行记录，最新的排在最前面。"""
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")

    stmt = (
        select(Execution)
        .where(Execution.case_id == case_id)
        .order_by(Execution.id.desc())   # 倒序：最近一次在最上面
        .limit(limit)
    )
    return db.scalars(stmt).all()
