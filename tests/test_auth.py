"""
tests/test_auth.py —— 认证接口测试（登录 / 当前用户 / 访问控制）。

【这个文件在测什么】
    不是测"功能能不能用"，而是测"不该进来的进不来"。
    功能测试证明"能进"，守卫测试才证明"别人进不来"。
    一个鉴权系统最怕的不是登不上，而是**不登也能进**。

【怎么组织】
    一、登录接口     —— 对的能进，错的进不来，提示不能泄露"用户是否存在"
    二、token 校验   —— 不带 / 伪造 / 过期 / 用户已删，一律 401
    三、访问控制     —— 三组业务接口无 token 全拦，健康检查和首页保持公开
    四、默认管理员   —— 首次启动必须自动建，且重复调用不会建第二个

【用到的两个关键技巧】
    1. 造过期 token：不能调 create_access_token（它永远发未来的有效期），
       所以直接用 jwt.encode 手写一个 exp 在过去的 token。
    2. 用 anon_client 模拟"没登录的人"，用 client 模拟"已登录的人"。
"""

import base64
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.models import User
from app.routers.auth import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USERNAME,
    ensure_default_admin,
)
from app.security import ALGORITHM, SECRET_KEY, hash_password

# 登录请求体，多处复用
ADMIN_CREDENTIALS = {"username": DEFAULT_ADMIN_USERNAME, "password": DEFAULT_ADMIN_PASSWORD}


def _login_token(client) -> str:
    """走一次登录拿 token。测试里需要"另一个身份的 token"时用。"""
    r = client.post("/api/auth/login", json=ADMIN_CREDENTIALS)
    assert r.status_code == 200
    return r.json()["access_token"]


# ============================================================
# 一、登录接口
# ============================================================
def test_login_success_returns_token(anon_client):
    """正确的用户名密码能换到 token。"""
    r = anon_client.post("/api/auth/login", json=ADMIN_CREDENTIALS)

    assert r.status_code == 200
    body = r.json()
    assert body["access_token"]          # 非空字符串
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 8 * 60 * 60   # 8 小时 = 28800 秒
    # 关键：响应里绝不能出现任何跟密码有关的字段
    assert "password" not in body
    assert "password_hash" not in body


def test_login_wrong_password_401(anon_client):
    """密码错 → 401，且带 WWW-Authenticate 头（HTTP 规范要求）。"""
    r = anon_client.post(
        "/api/auth/login",
        json={"username": DEFAULT_ADMIN_USERNAME, "password": "definitely-wrong"},
    )

    assert r.status_code == 401
    assert r.headers.get("www-authenticate") == "Bearer"


def test_login_unknown_user_401(anon_client):
    """用户不存在 → 也是 401，不是 404。"""
    r = anon_client.post(
        "/api/auth/login",
        json={"username": "no-such-user-xyz", "password": "whatever"},
    )

    assert r.status_code == 401


def test_login_unknown_user_same_message_as_wrong_password(anon_client):
    """
    用户不存在 和 密码错误，必须回**完全一样**的提示。

    这条是防"用户名枚举"：如果两者提示不同，攻击者拿一个字典跑一遍，
    就能筛出哪些用户名真实存在，接下来只针对这些账号爆破密码。
    状态码和 detail 都必须一致，多一个字都算漏洞。
    """
    r1 = anon_client.post(
        "/api/auth/login",
        json={"username": "no-such-user-xyz", "password": "whatever"},
    )
    r2 = anon_client.post(
        "/api/auth/login",
        json={"username": DEFAULT_ADMIN_USERNAME, "password": "whatever"},
    )

    assert r1.status_code == r2.status_code == 401
    assert r1.json()["detail"] == r2.json()["detail"] == "用户名或密码错误"


def test_login_inactive_user_403(anon_client, db):
    """账号被停用 → 403（密码对也不让进）。"""
    admin = db.query(User).filter(User.username == DEFAULT_ADMIN_USERNAME).one()
    admin.is_active = False
    db.commit()

    r = anon_client.post("/api/auth/login", json=ADMIN_CREDENTIALS)

    assert r.status_code == 403
    assert "停用" in r.json()["detail"]


def test_login_password_over_72_bytes_rejected(anon_client):
    """
    超过 72 字节的密码在入口就被拒（422），不让它走到 bcrypt。

    bcrypt 只认前 72 字节，超长部分会被**静默丢弃**。
    如果不拦住，用户设了 100 位密码，实际只有前 72 位生效 ——
    他自己不知道，还以为是安全的。所以在 schema 层就卡死。
    """
    r = anon_client.post(
        "/api/auth/login",
        json={"username": DEFAULT_ADMIN_USERNAME, "password": "a" * 73},
    )

    assert r.status_code == 422


def test_login_empty_username_rejected(anon_client):
    """空用户名直接 422，不查库。"""
    r = anon_client.post("/api/auth/login", json={"username": "", "password": "x"})

    assert r.status_code == 422


# ============================================================
# 二、token 校验（GET /api/auth/me）
# ============================================================
def test_me_with_valid_token(anon_client):
    """带正确 token → 200，返回自己的信息，且**不含 password_hash**。"""
    token = _login_token(anon_client)

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 200
    body = r.json()
    assert body["username"] == DEFAULT_ADMIN_USERNAME
    assert body["is_active"] is True
    assert "password_hash" not in body   # 哈希绝不能出网


def test_me_without_token_401(anon_client):
    """完全不带 Authorization → 401。"""
    r = anon_client.get("/api/auth/me")

    assert r.status_code == 401
    assert r.headers.get("www-authenticate") == "Bearer"


def test_me_with_garbage_token_401(anon_client):
    """带一个乱七八糟的字符串 → 401（不是 500）。"""
    r = anon_client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"})

    assert r.status_code == 401


def test_me_with_wrong_scheme_401(anon_client):
    """
    用 Basic 而不是 Bearer → 401。
    HTTPBearer 只认 Bearer；scheme 不对时 credentials 为 None，走"没带 token"分支。
    """
    r = anon_client.get("/api/auth/me", headers={"Authorization": "Basic YWRtaW46MTIz"})

    assert r.status_code == 401


def test_me_with_expired_token_401(anon_client):
    """
    过期 token → 401。

    这里故意不用 create_access_token，因为它只会发"未来有效"的 token。
    直接手写一个 exp 在一小时前的 payload，模拟"用户挂了很久页面"的真实情况。
    """
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": "1",
            "exp": now - timedelta(hours=1),   # 已经过期
            "iat": now - timedelta(hours=9),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})

    assert r.status_code == 401


def test_me_with_wrong_secret_401(anon_client):
    """
    用别的密钥签的 token → 401。

    这是最重要的一条：证明签名真的在验。
    如果服务端不验签，任何人自己造一个 sub=1 的 token 就能冒充管理员。
    """
    forged = jwt.encode({"sub": "1", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                        "attacker-guessed-secret", algorithm=ALGORITHM)

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})

    assert r.status_code == 401


def test_me_with_alg_none_token_401(anon_client):
    """
    算法混淆攻击：把 header 里的 alg 改成 "none"，去掉签名 → 必须 401。

    历史上不少 JWT 库踩过这个坑（CVE-2015-9235 一类的"alg=none"绕过）。
    我们的 decode 显式写了 algorithms=[ALGORITHM]，只接受 HS256，
    所以 "none" 签名的 token 会被直接拒掉。
    """
    # exp 用 unix 时间戳（整数）。JWT 规范里 exp 就是数字，
    # 塞 datetime 对象的话 json.dumps 会直接报不可序列化。
    payload = {"sub": "1", "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())}
    header = {"alg": "none", "typ": "JWT"}

    def _b64(obj: dict) -> str:
        """把 dict 转成 JWT 各段要求的 base64url（去掉末尾的 =）。"""
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    none_token = f"{_b64(header)}.{_b64(payload)}."   # 第三段（签名）为空

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {none_token}"})

    assert r.status_code == 401


def test_me_token_of_deleted_user_401(anon_client, db):
    """
    token 本身合法（没过期、签名对），但对应的用户已被删 → 401。

    这条验证 get_current_user 的第二步：**每次都回库查用户还在不在**。
    只验签名是不够的 —— 离职员工的 token 在 8 小时内依然"签名有效"，
    必须靠查库才能立即失效。
    """
    token = _login_token(anon_client)

    db.query(User).delete()   # 把用户删掉，token 里的 sub 就指向空气了
    db.commit()

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 401


def test_me_token_of_inactive_user_401(anon_client, db):
    """
    用户被停用后，旧 token 也立刻失效。

    这是"停用"和"删除"之外最容易漏的一条：管理员点了停用，
    但对方手里还有 8 小时有效的 token，如果只查存在性不查 is_active，
    停用就形同虚设，得等 token 自然过期。
    """
    token = _login_token(anon_client)

    admin = db.query(User).one()
    admin.is_active = False
    db.commit()

    r = anon_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 401


# ============================================================
# 三、访问控制：三组业务接口必须要求登录
# ============================================================
@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/projects"),
        ("post", "/api/projects"),
        ("get", "/api/projects/1"),
        ("get", "/api/cases"),
        ("post", "/api/cases"),
        ("get", "/api/environments"),
        ("post", "/api/environments"),
    ],
)
def test_business_routes_require_auth(anon_client, method, path):
    """
    没登录访问任何业务接口 → 401。

    【为什么用参数化写成一张表】
        鉴权是在 APIRouter 上统一加的，最容易出的问题是"加了两个文件、漏了第三个"。
        把关键接口列成清单逐条打一遍，漏加的那个会立刻红。
        这比人工去数"我改了哪几个文件"可靠得多。
    """
    kwargs = {"json": {}} if method == "post" else {}
    r = getattr(anon_client, method)(path, **kwargs)

    assert r.status_code == 401


def test_health_is_public(anon_client):
    """健康检查不需要登录 —— 否则监控系统探活会被 401 打回来。"""
    assert anon_client.get("/api/health").status_code == 200


def test_root_page_is_public(anon_client):
    """
    首页 HTML 不需要登录。

    登录页本身就是这个单页里的一块（遮罩层），
    如果连首页都要 token，浏览器永远拿不到登录界面，死循环。
    """
    r = anon_client.get("/")

    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_docs_is_public(anon_client):
    """/docs 保持公开，方便调试。生产环境是否关掉可以另作决定。"""
    assert anon_client.get("/docs").status_code == 200


def test_business_route_works_after_login(client):
    """已登录的 client 能正常访问业务接口 —— 证明拦截没有误伤。"""
    assert client.get("/api/projects").status_code == 200


# ============================================================
# 四、默认管理员
# ============================================================
def test_default_admin_exists(db):
    """每个测试建完表都应该有一个 admin 账号（由 conftest 保证）。"""
    users = db.query(User).all()

    assert len(users) == 1
    assert users[0].username == DEFAULT_ADMIN_USERNAME
    assert users[0].is_active is True
    # 存的是哈希，不是明文
    assert users[0].password_hash != DEFAULT_ADMIN_PASSWORD
    assert users[0].password_hash.startswith("$2b$")


def test_ensure_default_admin_is_idempotent(db):
    """
    连续调两次 ensure_default_admin，用户数还是 1。

    这条守的是"重复启动"场景：服务重启、uvicorn --reload 改文件、
    或者测试里每个 case 都调一次。如果不做存在性判断，
    第二次就会撞 username 唯一约束，启动直接崩。
    """
    ensure_default_admin()
    ensure_default_admin()

    assert db.query(User).count() == 1


def test_password_is_hashed_not_stored_plain(db):
    """
    库里存的必须是 bcrypt 哈希，长度固定 60 字符。

    顺手验证一下 bcrypt 的输出格式：$2b$ + cost + 53 字符。
    如果哪天有人把 hash_password 改成 return password，
    这条会立刻红 —— 这是最贵的一类 bug，因为发现了往往已经泄露了。
    """
    admin = db.query(User).one()

    assert len(admin.password_hash) == 60
    assert admin.password_hash != DEFAULT_ADMIN_PASSWORD
    # 同样的密码每次哈希结果都不同（盐随机），所以不能靠"哈希相等"判断密码相同
    assert hash_password(DEFAULT_ADMIN_PASSWORD) != admin.password_hash