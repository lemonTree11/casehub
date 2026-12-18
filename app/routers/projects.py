"""
【这个文件是干什么的】项目相关接口 —— /api/projects 下的增删改查。

路由文件只做三件事：
    1. 收请求（参数由 FastAPI 自动解析、校验）
    2. 调数据库（拿 Session 查/改）
    3. 返回结果（按 response_model 序列化）

业务逻辑复杂起来以后，会把"真正干活"的部分抽到 service 层，
但现在量小，直接写在这里更直观。

本文件提供 5 个接口：
    GET    /api/projects          列表
    POST   /api/projects          新建
    GET    /api/projects/{id}     详情
    PATCH  /api/projects/{id}     更新（部分字段）
    DELETE /api/projects/{id}     删除（连带删下面的用例）
"""

import time

from fastapi import APIRouter, Depends, HTTPException, Query

# select：SQLAlchemy 2.0 的查询构造器，写法是 select(模型).where(条件)
from sqlalchemy import case, func, select

# Session：会话类型，只用来做类型标注，方便 IDE 提示
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Case, Environment, Execution, Project
from ..pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, paginate
from ..schemas import (
    Page,
    ProjectCreate,
    ProjectOut,
    ProjectStats,
    ProjectUpdate,
    RunCaseResult,
    RunSummary,
    TrendPoint,
)
from ..runner import execute_case as run_case
from ..security import get_current_user

# ========== 创建路由对象 ==========
# APIRouter 相当于"一组接口的容器"，最后在 main.py 里 include_router 挂到 app 上。
#
# prefix="/api/projects"：本文件所有路径都自动带上这个前缀，
#   所以下面写 @router.get("") 实际就是 GET /api/projects
#
# tags=["项目"]：在 /docs 页面上把这些接口归到一个叫"项目"的分组里，看起来清爽
#
# dependencies=[Depends(get_current_user)]：**整个文件的门卫**。
#   写在 APIRouter 上，本文件每一个接口在进入函数前都会先验 token。
#   加这一行 = 7 个接口全部受保护，不用逐个函数改签名。
#   没带 token / token 过期 → 直接 401，业务代码一行都不会执行。
#   注意 auth.py 里没有这一行，因为登录接口必须能匿名访问。
router = APIRouter(
    prefix="/api/projects",
    tags=["项目"],
    dependencies=[Depends(get_current_user)],
)


# ========== 1. 列表 ==========
# @router.get 是装饰器，把下面这个函数注册成"处理 GET 请求"的接口。
#
# response_model=list[ProjectOut]：
#   声明响应结构是"ProjectOut 的数组"。
#   作用有三：① /docs 里显示返回示例 ② 自动过滤多余字段（不会把不该给的字段漏出去）
#   ③ 自动把 ORM 对象转成 JSON
#
# summary="项目列表"：/docs 上这个接口的标题
@router.get("", response_model=Page[ProjectOut], summary="项目列表（分页）")
def list_projects(
    # 分页参数用 Query 声明，FastAPI 会从 ?page=2&page_size=10 里解析。
    #   ge=1        ：页码最小 1，传 0 或 -1 直接 422，不会进到业务代码
    #   le=100      ：每页最多 100 条。**这个上限很重要** ——
    #                 不限制的话，有人传 page_size=999999 等于把分页关掉了，
    #                 一次把全表读进内存，正好是分页要防的事。
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="每页条数"),
    db: Session = Depends(get_db),
):
    """
    返回结构变成了分页容器（不再是纯数组）：
        { "items": [...], "total": 2, "page": 1, "page_size": 20, "pages": 1 }

    【这个改动是破坏性的，要知道影响谁】
        老调用方写的是 `for p in resp.json()`，现在必须改成 `resp.json()["items"]`。
        前端三处调用和八条测试已经同步改了 —— 这就是"接口是契约"的实际代价：
        改了结构，所有消费方都得跟着改，所以改之前要先评估影响面。

    具体实现只有两行：拼语句、交给 paginate()。
    分页的通用逻辑（数总数、算页数）都在 app/pagination.py 里，三个列表接口共用。
    """
    stmt = select(Project).order_by(Project.id)
    return paginate(db, stmt, page, page_size)


# ========== 2. 新建 ==========
# status_code=201：创建成功应该返回 201 Created（REST 规范），默认是 200
@router.post("", response_model=ProjectOut, status_code=201, summary="新建项目")
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    """
    payload: ProjectCreate
        请求体参数。没加 Query/Body 之类标记时，FastAPI 会根据类型判断：
        是 Pydantic 模型 → 当作 JSON 请求体解析并校验。
        字段不合法（比如 name 为空）会直接返回 422，根本不会进函数体。

    流程：
        1. 先查重名 —— 给用户一个清楚的 409，而不是等数据库抛出难懂的约束错误
        2. 用 payload.model_dump() 把 Pydantic 模型转成 dict，** 展开后传给 Project()
        3. db.add → db.commit → db.refresh 三连
    """

    # db.scalar(...) 取第一条结果（没有就是 None）
    exists = db.scalar(select(Project).where(Project.name == payload.name))
    if exists:
        # HTTPException：抛出后 FastAPI 自动转成对应状态码的 JSON 响应
        # 格式：{"detail": "项目名 xxx 已存在"}
        raise HTTPException(status_code=409, detail=f"项目名 {payload.name} 已存在")

    # model_dump() 把 {"name": "...", "description": "..."} 变成 dict
    # Project(**dict) 等价于 Project(name=..., description=...)
    project = Project(**payload.model_dump())

    # add    ：把对象放进会话（此时还没写库，只是"登记待插入"）
    # commit ：真正执行 INSERT，事务提交
    # refresh：INSERT 后自增的 id 和数据库默认值（created_at）还没同步到对象上，
    #           refresh 会重新 SELECT 一遍，把这些值补回来
    #           —— 不 refresh 的话，返回的 created_at 会是 None，响应体里就缺字段
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


# ========== 3. 详情 ==========
# 路径里的 {project_id} 会被 FastAPI 按函数参数名自动绑定：
# 请求 GET /api/projects/5 → project_id=5（并且自动转成 int）
@router.get("/{project_id}", response_model=ProjectOut, summary="项目详情")
def get_project(project_id: int, db: Session = Depends(get_db)):
    # db.get(模型, 主键值) 是最直接的按主键查询，比 select(...).where(...) 更短
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


# ========== 4. 更新 ==========
# 这里用 PATCH 而不是 PUT，是刻意的：
#   PUT   = 整体替换，没传的字段会被清空
#   PATCH = 部分更新，只改传了的字段
# 对"改个描述"这种场景，PATCH 更合适，也不会误伤别的字段。
@router.patch("/{project_id}", response_model=ProjectOut, summary="更新项目")
def update_project(project_id: int, payload: ProjectUpdate, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    # model_dump(exclude_unset=True) 是 PATCH 的关键：
    #   它只返回"请求里确实带了"的字段。
    #   比如只传 {"description": "新描述"}，这里就只得到 {"description": "新描述"}，
    #   不会把 name=None 也带进来（否则 name 会被改成 None，直接违反非空约束）。
    #
    # setattr 逐个赋值到 ORM 对象上，SQLAlchemy 会发现属性变了，
    # commit 时只 UPDATE 变化的列。
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, field, value)

    db.commit()
    db.refresh(project)
    return project


# ========== 5. 删除 ==========
# status_code=204：删除成功没有响应体（No Content），这是 REST 规范
@router.delete("/{project_id}", status_code=204, summary="删除项目")
def delete_project(project_id: int, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    # 只写了删项目这一句，但 models.py 里 Project.cases 配了
    # cascade="all, delete-orphan"，所以它下面的用例会被一起删掉。
    # 如果不配 cascade，这里会报外键约束错误，或者留下孤立用例。
    db.delete(project)
    db.commit()


# ========== 6. 批量执行 ==========
# 路径比 /api/projects/{project_id} 多一段，按路径段数匹配，不冲突。
#
# 注意：这是同步串行执行 —— 请求进来后，这个工作线程一条一条跑完才返回。
# 10 条用例、每条 1 秒，响应就要等 10 秒；被测服务慢的话更久。
# 开发期够用；要做几百条的大批量，得改成后台任务 + 轮询进度（后面阶段再说）。
@router.post("/{project_id}/run", response_model=RunSummary, summary="批量执行项目下所有用例")
def run_project(
    project_id: int,
    env_id: int | None = Query(None, description="执行环境 id，不传则使用默认环境"),
    db: Session = Depends(get_db),
):
    """
    把项目下的用例全跑一遍，返回汇总 + 每条明细。

    三个设计取舍：
        1. 用例为空时返回 total=0，而不是报错 —— "跑一个空项目"本身是合法操作
        2. 所有执行记录最后一次性 commit，而不是每条都 commit ——
           10 条变 1 次写盘，事务开销小得多
        3. 结果按用例 id 升序 —— 和创建顺序一致，方便对照
    """
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    cases = db.scalars(
        select(Case).where(Case.project_id == project_id).order_by(Case.id)
    ).all()

    # ---- 决定环境（和不传 env_id 的单条执行是同一套规则）----
    environment: Environment | None = None
    if env_id is not None:
        environment = db.get(Environment, env_id)
        if not environment:
            raise HTTPException(status_code=404, detail=f"环境 {env_id} 不存在")
    else:
        environment = db.scalar(
            select(Environment).where(Environment.is_default.is_(True))
        )

    base_url = environment.base_url if environment else None
    common_headers = environment.headers if environment else None

    started = time.perf_counter()
    results: list[RunCaseResult] = []

    for case in cases:
        # 单条执行器只管"发请求 + 判断"，落库在这一层统一做
        outcome = run_case(case, base_url=base_url, common_headers=common_headers)

        db.add(
            Execution(
                case_id=case.id,
                env_id=environment.id if environment else None,
                env_name=environment.name if environment else "",
                passed=outcome["passed"],
                reason=outcome["reason"],
                expected_status=outcome["expected_status"],
                actual_status=outcome["actual_status"],
                elapsed_ms=outcome["elapsed_ms"],
                response_body=outcome["response_body"],
                error=outcome["error"],
            )
        )

        results.append(
            RunCaseResult(
                case_id=case.id,
                title=case.title,
                passed=outcome["passed"],
                actual_status=outcome["actual_status"],
                elapsed_ms=outcome["elapsed_ms"],
                error=outcome["error"],
                reason=outcome["reason"],
            )
        )

    # 所有执行记录一次性提交。
    # run_case 保证不抛异常，所以正常情况下这里一定完整写完；
    # 万一中间出意外，整个事务回滚 —— 宁可一条不记，也不要只记一半，
    # 否则历史里的"通过率"就失真了。
    db.commit()

    duration_ms = int((time.perf_counter() - started) * 1000)
    passed_count = sum(1 for r in results if r.passed)

    return RunSummary(
        project_id=project_id,
        env_id=environment.id if environment else None,
        env_name=environment.name if environment else "",
        total=len(results),
        passed=passed_count,
        failed=len(results) - passed_count,
        duration_ms=duration_ms,
        results=results,
    )


# ========== 7. 项目统计 ==========
# 只读接口，不改任何数据，纯粹是把 executions 表里的原料做成一张"体检报告"。
@router.get("/{project_id}/stats", response_model=ProjectStats, summary="项目统计")
def project_stats(project_id: int, db: Session = Depends(get_db)):
    """
    给一个项目做体检，回答四个问题：
        1. 一共有多少条用例？按优先级怎么分布？
        2. 有多少条从来没跑过？
        3. 按"每条用例最近一次"算，现在通过几条、挂几条？
        4. 最近几天每天跑了多少、通过率多少？
    """
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    cases = db.scalars(select(Case).where(Case.project_id == project_id)).all()
    total = len(cases)
    case_ids = [c.id for c in cases]

    # ---- 每条用例的"最近一次执行" ----
    # 思路：先分组取每条用例的最大 execution id（id 是自增的，最大即最新），
    # 再用这个 id 集合反查记录。一条用例跑了 20 次，这里只认最后那一次。
    latest = []
    if case_ids:
        latest_ids = (
            select(func.max(Execution.id))
            .where(Execution.case_id.in_(case_ids))
            .group_by(Execution.case_id)
        )
        latest = db.scalars(select(Execution).where(Execution.id.in_(latest_ids))).all()

    last_pass = sum(1 for e in latest if e.passed)
    last_fail = len(latest) - last_pass
    never_run = total - len(latest)
    pass_rate = round(last_pass / len(latest), 4) if latest else 0.0

    # ---- 优先级分布 ----
    priority_breakdown: dict[str, int] = {}
    for c in cases:
        priority_breakdown[c.priority] = priority_breakdown.get(c.priority, 0) + 1

    # ---- 按天趋势 ----
    # func.date() 把时间戳截成 'YYYY-MM-DD'，然后按它分组。
    # case((条件, 1), else_=0) 是 SQL 里的三元：通过计 1、失败计 0，
    # 这样 sum 出来就是"当天通过了几次"。
    trend: list[TrendPoint] = []
    if case_ids:
        rows = db.execute(
            select(
                func.date(Execution.executed_at).label("day"),
                func.count().label("total"),
                func.sum(
                    case((Execution.passed.is_(True), 1), else_=0)
                ).label("passed"),
            )
            .where(Execution.case_id.in_(case_ids))
            .group_by(func.date(Execution.executed_at))
            .order_by(func.date(Execution.executed_at))
        ).all()

        # 只留最近 7 个有数据的日子。在 Python 里切片而不是写 SQL 的日期条件，
        # 是为了不绑定 SQLite 的 date('now','-7 days') 语法，以后换 MySQL 也能跑。
        for day, day_total, day_passed in rows[-7:]:
            p = int(day_passed or 0)
            trend.append(
                TrendPoint(
                    date=str(day),
                    total=day_total,
                    passed=p,
                    pass_rate=round(p / day_total, 4) if day_total else 0.0,
                )
            )

    return ProjectStats(
        project_id=project_id,
        total_cases=total,
        never_run=never_run,
        last_pass=last_pass,
        last_fail=last_fail,
        pass_rate=pass_rate,
        priority_breakdown=priority_breakdown,
        trend=trend,
    )
