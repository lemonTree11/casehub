"""
app/routers/auth.py —— 认证接口：/api/auth 下的登录与当前用户。

【这个文件和别的路由文件有个关键区别】
    别的路由文件都在 APIRouter 上加了"必须登录"的门卫（见文件末尾说明），
    但**这个文件不能加** —— 登录接口本身如果要求先登录，就永远进不去了。
    这就是"锁门的人必须站在门外面"。

本文件提供 3 个东西：
    POST /api/auth/login   登录，换 token        （公开）
    GET  /api/auth/me      查当前登录的是谁       （需登录）
    ensure_default_admin() 首次启动时创建默认管理员（不是接口，是个函数）
"""

import os

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import SessionLocal, get_db
from ..models import User
from ..schemas import LoginRequest, TokenOut, UserOut
from ..security import create_access_token, get_current_user, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["认证"])

# ============================================================
# 默认管理员
# ============================================================
# 用户名固定 admin；密码从环境变量读，读不到用 admin123。
#
# 【为什么要有这个东西】
#    加了鉴权之后，如果库里一个用户都没有，谁也登不进去 ——
#    系统把自己锁死了。所以首次启动必须自动造一个能进去的账号。
#
# 【上线前必须做的事】
#    通过环境变量设一个强密码：
#        $env:CASEHUB_ADMIN_PASSWORD = "一个够长的密码"
#    admin123 只适合本地开发，绝不能带到有外网访问的环境。
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = os.environ.get("CASEHUB_ADMIN_PASSWORD", "admin123")


def ensure_default_admin() -> None:
    """
    如果 users 表是空的，就创建一个默认管理员。

    【为什么这个函数是幂等的】
        main.py 每次启动都会调它，conftest 每个测试建完表也会调它。
        必须有"已经有用户就什么都不做"的判断，否则第二次启动会撞
        username 唯一约束直接报错，或者每次都新建一个同名用户（不可能，有 unique）。
        所以第一句就是"有没有用户，有就返回"。

    【为什么自己开 Session 而不是用依赖注入的 db】
        这个函数不是接口，没有请求上下文，拿不到 Depends 注入的会话。
        而且它会在"应用启动"这种时机被调用，只能在函数内部自己开一个。
        with SessionLocal() as db: 会在退出时自动 close，不会漏连接。
    """
    with SessionLocal() as db:
        # limit(1) + scalar：只关心"有没有用户"，不需要把全部查出来
        if db.scalar(select(User).limit(1)) is not None:
            return

        admin = User(
            username=DEFAULT_ADMIN_USERNAME,
            password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
        )
        db.add(admin)
        db.commit()

        # 只在真正创建时打印，避免每次启动刷屏
        print(
            f"[CaseHub] 已创建默认管理员：{DEFAULT_ADMIN_USERNAME} / {DEFAULT_ADMIN_PASSWORD}\n"
            f"[CaseHub] 上线前请通过环境变量 CASEHUB_ADMIN_PASSWORD 设置强密码。"
        )


# ============================================================
# 一、登录（公开接口）
# ============================================================
# 注意这里没有 dependencies=[...]，是故意的：
# 登录是"拿到身份"的入口，不能要求先有身份。
@router.post("/login", response_model=TokenOut, summary="登录换取 token")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    """
    校验用户名密码，通过就发一张 JWT。

    【整个流程只有四步】
        1. 按用户名查人
        2. 校验密码
        3. 检查账号是否停用
        4. 签发 token

    【失败时统一回 401 + 同一句话】
        三种失败情况（用户不存在 / 密码错 / 账号停用）如果回不同提示，
        攻击者就能靠提示差异判断"这个用户名存在吗"。
        尤其"用户不存在"和"密码错误"必须完全一样，
        否则等于给对方一个用户名枚举接口。

    【为什么要准备一个假哈希】
        如果用户不存在就直接 return，请求会很快返回；
        而用户存在时要跑 0.2 秒 bcrypt。
        攻击者测量响应时间就能判断用户名是否存在（这叫时序攻击）。
        所以用户不存在时也假装校验一次，让两条路径耗时一致。
        这一步不影响功能，纯粹是防探测。
    """
    user = db.scalar(select(User).where(User.username == payload.username))

    if user is None:
        # 走一次假的哈希校验，把耗时拉平（返回值不用，丢弃即可）
        verify_password(payload.password, _DUMMY_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 密码对了，但账号被停用 —— 提示可以具体一点，
    # 因为此时对方已经证明了自己知道密码，告诉他"账号停了"不泄露额外信息
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该账号已被停用，请联系管理员",
        )

    token, expires_in = create_access_token(user.id)
    return TokenOut(access_token=token, expires_in=expires_in)


# 假哈希：一个固定字符串的 bcrypt 结果，仅用于上面的"耗时拉平"。
# 内容是 "casehub-dummy-password" 的哈希，没有对应的真实账号。
_DUMMY_HASH = hash_password("casehub-dummy-password")


# ============================================================
# 二、当前用户（需登录）
# ============================================================
@router.get("/me", response_model=UserOut, summary="当前登录用户")
def me(current: User = Depends(get_current_user)):
    """
    返回当前 token 对应的用户。

    【前端拿它干什么】
        刷新页面时，localStorage 里还存着 token，但不知道还有效吗、是谁。
        调一次 /me：
            200 → token 有效，拿到用户名，直接进主界面
            401 → token 过期或无效，清掉 token 显示登录页

        这比"解析 JWT 里的 exp 自己算"可靠，因为只有服务端知道密钥和真实状态
        （比如用户可能被停用了，但 token 还没过期）。
    """
    return current


# ============================================================
# 关于"怎么保护其他接口"
# ============================================================
# 不是在这里写，而是在三个业务路由文件里各加一行：
#
#     router = APIRouter(
#         prefix="/api/projects",
#         tags=["项目"],
#         dependencies=[Depends(get_current_user)],   # ← 这一行
#     )
#
# 这一行的效果：该文件下所有接口在进入函数之前，都会先跑一遍 get_current_user。
# 没带 token / token 过期 / 用户被删 → 直接 401，业务代码一行都不会执行。
#
# 【为什么不写成中间件】
#    中间件能拦截所有请求，但要自己解析路径来判断"这个接口要不要放行"，
#    比如 /api/health、/api/auth/login、/ 都得白名单。
#    用 APIRouter 的 dependencies 是"按文件声明"，加新路由文件时不会忘记，
#    也不会误伤静态文件。声明式比命令式更难出错。