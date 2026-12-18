"""
【这个文件是干什么的】环境相关接口 —— /api/environments 下的增删改查。

环境这个概念的来历：
    接口测试用例通常只写"路径"（/login），域名由运行时的环境决定。
    这样同一批用例能在测试、预发、生产之间切换，不用逐条改 URL。
    这个文件就是管理这些"域名 + 公共请求头"的。

本文件提供 5 个接口：
    GET    /api/environments          列表
    POST   /api/environments          新建
    GET    /api/environments/{id}     详情
    PATCH  /api/environments/{id}     更新
    DELETE /api/environments/{id}     删除

一条重要业务规则：**全局只能有一个默认环境**。
    is_default=True 的那一个，在不传 env_id 执行时被自动选中。
    所以无论是新建还是更新，只要有人把自己的 is_default 设成 True，
    就要顺手把别的环境置为 False —— 这就是 _clear_other_defaults 的职责。
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Environment
from ..pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, paginate
from ..schemas import EnvironmentCreate, EnvironmentOut, EnvironmentUpdate, Page
from ..security import get_current_user

# dependencies=[Depends(get_current_user)]：整个文件的接口都要先登录。
# 认证相关说明见 app/security.py 的 get_current_user 与 projects.py 的路由定义处。
router = APIRouter(
    prefix="/api/environments",
    tags=["环境"],
    dependencies=[Depends(get_current_user)],
)


def _clear_other_defaults(db: Session, keep_id: int | None = None) -> None:
    """
    把除 keep_id 之外的所有环境的 is_default 置为 False。

    为什么要有这个函数？
        数据库层面没有"唯一布尔"的约束（技术上能做，但麻烦）。
        与其加复杂约束，不如在写入时用代码保证：
        谁设默认，别人就全部取消。

    注意它只改内存里的对象，commit 由调用方负责 ——
    这样新建和更新可以共用一份逻辑，还能和主操作放在同一个事务里。
    """
    rows = db.scalars(select(Environment).where(Environment.is_default.is_(True))).all()
    for env in rows:
        if env.id != keep_id:
            env.is_default = False


# ========== 1. 列表（分页）==========
@router.get("", response_model=Page[EnvironmentOut], summary="环境列表（分页）")
def list_environments(
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="每页条数"),
    db: Session = Depends(get_db),
):
    """
    环境数量一般很少（几个到十几个），分页看起来用不上。

    但三个列表接口的返回结构必须**保持一致** ——
    如果项目列表返回分页对象、环境列表返回纯数组，
    前端就得记住"这个要取 .items、那个不用"，多写两处 if 判断，
    以后加接口时也容易搞错。一致性比"省一层包装"重要。
    """
    stmt = select(Environment).order_by(Environment.id)
    return paginate(db, stmt, page, page_size)


# ========== 2. 新建 ==========
@router.post("", response_model=EnvironmentOut, status_code=201, summary="新建环境")
def create_environment(payload: EnvironmentCreate, db: Session = Depends(get_db)):
    """
    新建环境。

    两件事要按顺序做：
        1. 先查重名（给 409 这种"说得清"的错，而不是让数据库抛 IntegrityError → 500）
        2. 如果这个环境被设成默认，把别人的默认取消掉（全局只能有一个默认）

    第 2 步里那个 db.flush() 是这类代码的经典陷阱：
        db.add() 只是把对象放进会话，env.id 还是 None；
        _clear_other_defaults 需要"排除自己"，没有 id 就排不掉。
        flush 会把 INSERT 真正发出去（但不提交事务），此时 id 才可用。
    """
    # 先查重名，给清晰的 409
    if db.scalar(select(Environment).where(Environment.name == payload.name)):
        raise HTTPException(status_code=409, detail=f"环境名 {payload.name} 已存在")

    env = Environment(**payload.model_dump())
    db.add(env)

    if env.is_default:
        # flush 会把对象真正插进数据库（还没 commit），这样 env.id 才是真实值，
        # _clear_other_defaults 才能用它做"排除自己"的判断
        db.flush()
        _clear_other_defaults(db, keep_id=env.id)

    db.commit()
    db.refresh(env)
    return env


# ========== 3. 详情 ==========
@router.get("/{env_id}", response_model=EnvironmentOut, summary="环境详情")
def get_environment(env_id: int, db: Session = Depends(get_db)):
    """
    环境详情。

    单独提供这个接口主要是给"编辑环境"那个弹窗用：
        打开弹窗要拿到当前值（含 headers 原文），列表里的 EnvironmentOut 其实也够用，
        但保持"资源有地址"的一致性更省心（将来要做分享链接，直接就有）。
    """
    env = db.get(Environment, env_id)
    if not env:
        raise HTTPException(status_code=404, detail="环境不存在")
    return env


# ========== 4. 更新 ==========
@router.patch("/{env_id}", response_model=EnvironmentOut, summary="更新环境")
def update_environment(env_id: int, payload: EnvironmentUpdate, db: Session = Depends(get_db)):
    """
    局部更新环境（PATCH 语义，只改传了的字段）。

    这里有个容易写错的分支：只有"这次请求里确实带了 is_default=True"
    才去清别人的默认。如果写成 `if env.is_default:`（改完后的值），
    那么一个本来就是默认的环境，每次改名都会触发一次多余的全表 UPDATE ——
    功能上看不出问题，但会让"默认环境"这一列的写放大，也容易在并发下互相踩。
    """
    env = db.get(Environment, env_id)
    if not env:
        raise HTTPException(status_code=404, detail="环境不存在")

    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(env, field, value)

    # 只有"这次确实把 is_default 设成 True"时才需要清别人。
    # 用 data.get("is_default") 而不是 env.is_default ——
    # 后者可能本来就是 True，不该重复触发清理。
    if data.get("is_default"):
        db.flush()
        _clear_other_defaults(db, keep_id=env.id)

    db.commit()
    db.refresh(env)
    return env


# ========== 5. 删除 ==========
@router.delete("/{env_id}", status_code=204, summary="删除环境")
def delete_environment(env_id: int, db: Session = Depends(get_db)):
    """
    删环境。

    **不会**连带删执行历史，这是刻意的：executions 里存了 env_id + env_name 副本，
    环境没了历史仍能显示"当时用的是哪个环境"。
    代价是历史里的 env_id 可能指向一个不存在的行 —— 所以查询历史时绝不能 join environments，
    只能读副本字段（test_environments.py 里有一条测试专门守这件事）。
    """
    env = db.get(Environment, env_id)
    if not env:
        raise HTTPException(status_code=404, detail="环境不存在")
    # 注意：这里没配 cascade —— executions 里存的是 env_id + env_name 的副本，
    # 删环境不影响历史记录（历史里仍显示"当时用的环境名"），这是刻意设计。
    db.delete(env)
    db.commit()
