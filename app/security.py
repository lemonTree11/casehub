"""
app/security.py —— 认证相关的"底层工具"，不含任何 HTTP 逻辑。

这里只有四件事：
    1. hash_password()      把明文密码变成 bcrypt 哈希（存库用）
    2. verify_password()    用密码 + 哈希验证是否正确（登录用）
    3. create_access_token() 给用户签一张 JWT（登录成功时发）
    4. get_current_user()   从请求头里取出 token、验签、查用户（每个受保护接口用）

【为什么单独一个文件，不写在 routers/auth.py 里】
    routers/auth.py 负责"接口怎么写"（收什么、返回什么）；
    这个文件负责"密码和令牌怎么算"。
    分开的好处：
        - 想换算法（bcrypt → argon2）只改这里，接口代码不动
        - 测试时可以脱离 HTTP 单独测哈希和签名
        - 读代码时一眼能看出"安全相关的全在这"

【整体流程（把四个函数串起来看）】
    注册/初始化：明文密码 ──hash_password──► 哈希存进 users 表
                        （明文立刻丢弃，内存里都不留）

    登录：       用户输入密码 + 库里哈希 ──verify_password──► True/False
                 True ──create_access_token──► JWT 字符串给前端

    之后每个请求：前端带 JWT ──get_current_user──► 验签通过 + 查出 User
"""

import os
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import get_db
from .models import User

# ============================================================
# 配置：从环境变量读，读不到就用开发默认值
# ============================================================
# 【SECRET_KEY 是什么】
#    JWT 的签名密钥。签发时用它算出签名，校验时用它验算。
#    拿到它的人可以伪造任意用户的 token —— 所以它是整个系统最敏感的东西，
#    绝不能写死在代码里提交到 GitHub。
#
# 【现在的做法和上线后的差别】
#    现在：读不到环境变量就用这串开发默认值，图省事。
#          代价是"谁看了源码谁就能伪造 token"。
#    上线：必须通过环境变量注入一个随机长字符串，例如
#          $env:CASEHUB_SECRET_KEY = "<64 位随机串>"
#          生成方法：python -c "import secrets; print(secrets.token_urlsafe(48))"
#
# 这里刻意的设计：默认值只有开发时才生效，而且长度足够长，
# 不会因为"太短"被 PyJWT 直接拒绝（PyJWT 对 HS256 建议至少 32 字节）。
SECRET_KEY = os.environ.get(
    "CASEHUB_SECRET_KEY",
    "dev-only-secret-key-change-me-in-production-9f3a7c1e5b8d2a4f6c0e",
)

# 签名算法。HS256 = HMAC + SHA256，对称加密：签发和校验用同一个密钥。
# 另一种是 RS256（公私钥），适合"多个服务共享校验能力"的场景，
# 单服务用 HS256 足够，也简单得多。
ALGORITHM = "HS256"

# token 有效期。8 小时约等于一个工作日，
# 短了会频繁要求重新登录，长了泄漏后风险窗口太久。
ACCESS_TOKEN_EXPIRE_MINUTES = 8 * 60

# 日志里显示"是否在用开发默认密钥"，提醒上线前必须换掉
USING_DEFAULT_SECRET = "CASEHUB_SECRET_KEY" not in os.environ


# 【bcrypt 的代价因子（rounds）为什么做成可配置】
#   rounds=12 时算一次哈希约 0.2 秒 —— 这是**故意慢**的，目的是让暴力破解变贵。
#   但对测试是灾难：164 条测试每条都要登录一次（每次 verify 0.2 秒），
#   光密码校验就要几十秒。所以允许测试环境把它降到 4（快 256 倍）。
#
#   rounds 只存在哈希字符串里（$2b$12$...），验证时是从哈希里读出来的，
#   所以"生产用 12、测试用 4"不会互相干扰 —— 生产库里旧的 12 哈希照样能验。
#   默认值仍是 12，不设环境变量就完全是生产强度。
BCRYPT_ROUNDS = int(os.environ.get("CASEHUB_BCRYPT_ROUNDS", "12"))


# ============================================================
# 一、密码哈希
# ============================================================
def hash_password(password: str) -> str:
    """
    把明文密码哈希成可以存库的字符串。

    【bcrypt 的两个参数】
        password.encode()   —— bcrypt 只接受 bytes，Python 的 str 要先编码
        bcrypt.gensalt()    —— 生成随机盐。默认代价因子（rounds=12），
                               约 0.2 秒算一次。慢是故意的，见 models.py 里的说明。
                               rounds 可通过 BCRYPT_ROUNDS 调整（测试里降到 4）。

    【为什么返回 str 而不是 bytes】
        数据库列是 String，存 bytes 会变成 b'...' 这种带前缀的怪东西，
        所以统一 .decode("utf-8") 转成文本。
        bcrypt 的输出全是 ASCII，转 utf-8 不会有损失。

    【同样的密码每次结果都不同】
        因为盐是随机的。所以不能用"哈希值相等"判断密码是否正确，
        必须用下面的 verify_password()。
    """
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """
    校验密码是否正确。

    【checkpw 做了三件事】
        1. 从 password_hash 里取出当初用的盐
        2. 用同样的盐重新算一遍明文密码的哈希
        3. 比较两个哈希是否一致（内部用恒定时间比较，防时序攻击）

    【为什么返回值要包在 try 里】
        如果数据库里的哈希被手工改坏、或者格式不对，
        bcrypt 会抛 ValueError 而不是返回 False。
        对登录接口来说"哈希坏了"和"密码错了"应该是一样的结果：登录失败。
        所以这里统一吞掉异常返回 False，绝不让 500 暴露给外面 ——
        500 和 401 的差别会告诉攻击者"这个用户的记录有问题"。

    【恒定时间比较是什么】
        普通的字符串 == 在第一个不同字符处就返回，耗时和"前几位相同"有关。
        攻击者可以靠测响应时间一位一位猜出哈希。
        bcrypt 内部用的 hmac.compare_digest 无论哪里不同都花一样长的时间，堵住这条路。
    """
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ============================================================
# 二、JWT 签发
# ============================================================
def create_access_token(user_id: int) -> tuple[str, int]:
    """
    给指定用户签一张 JWT。

    返回 (token 字符串, 有效期秒数)。

    【JWT 长什么样】
        三段用点连接的 Base64 字符串：header.payload.signature
            eyJhbGciOiJIUzI1NiJ9  .  eyJzdWIiOiIxIiwiZXhwIjoxNzY2fQ  .  4f3a...
                 ↑ 算法声明              ↑ 载荷（用户 id 和过期时间）        ↑ 签名

        注意 payload 是**只编码不加密**的，任何人拿到 token 都能解出里面的内容。
        所以里面绝对不能放密码、手机号这类东西。
        我们只放用户 id，就算被看到也无所谓。

    【payload 里两个字段的含义】
        sub  —— subject，这个 token 属于谁。must be string（PyJWT 2.x 的硬要求），
                传 int 会直接抛异常，所以要 str(user_id)。
        exp  —— expiration，过期时间（UTC 时间戳）。
                PyJWT 校验时会自动检查，过期就抛 ExpiredSignatureError。
                采用"服务端说了算"的方式，比前端自己判断可靠得多（前端时间可以改）。

    【为什么不带 iat（签发时间）之外的更多信息】
        载荷越大，每个请求的请求头越大。
        JWT 是"无状态"的：服务端不存 session，所以要在每次请求时重新查库确认用户还在。
        这也是为什么我们没有把 username 塞进去然后直接用 ——
        用户改名后 token 里的旧名字会一直用到过期。
    """
    expire_seconds = ACCESS_TOKEN_EXPIRE_MINUTES * 60
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),                                  # 必须是字符串
        "exp": now + timedelta(seconds=expire_seconds),       # 过期时间
        "iat": now,                                           # 签发时间，便于排查
    }
    token = jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)
    return token, expire_seconds


# ============================================================
# 三、从请求里取出当前用户（依赖注入）
# ============================================================
# HTTPBearer 是 FastAPI 提供的"安全方案声明"：
#   1. 它会自动从 Authorization: Bearer xxx 里取出 xxx
#   2. 它让 /docs 页面右上角出现 Authorize 按钮，可以粘贴 token 后调试所有接口
#   3. auto_error=False 表示"没带 token 时不要自己报错，交给下面判断"。
#      默认是 True，会在缺少 token 时直接抛 403。
#      我们设 False 是为了统一报 401（语义更准：未认证，而不是无权限）。
bearer_scheme = HTTPBearer(auto_error=False)

# 统一的 401 响应。多处复用，避免措辞不一致。
# WWW-Authenticate: Bearer 是 HTTP 规范要求带的，客户端据此知道该用哪种认证方式。
CREDENTIALS_EXCEPTION = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="未登录或登录已过期，请重新登录",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """
    受保护接口的"门卫"：验 token、查用户，任一环节失败就 401。

    用法（三种，效果一样，按覆盖面从小到大）：
        ① 单个接口：  def f(user: User = Depends(get_current_user))
        ② 整个路由：  APIRouter(dependencies=[Depends(get_current_user)])
        ③ 全局：      app = FastAPI(dependencies=[...])   ← 本项目没用，因为登录接口本身要放行

    本项目用的是 ②：三个业务路由文件各加一行，
    21 个接口一次全保护上，不用挨个函数改签名。

    【校验分四步，任何一步失败都是 401】
        1. 请求头里有没有 token        —— 没带 / 格式不是 Bearer
        2. 签名对不对、有没有过期      —— PyJWT 验签失败或过期
        3. token 里的用户 id 还在不在   —— 用户可能被删了
        4. 用户是否被停用               —— is_active=False

    【第 3 步为什么必须查库】
        JWT 是无状态的，服务端没存"谁登录了"。
        所以 token 即使在有效期内，用户被删除后也不能继续访问 ——
        不查库的话，删掉的账号能一直用到 token 过期（最长 8 小时）。
        这是"无状态"换来的便利所付出的代价：每个请求多一次按主键查询。
        用户表很小、有主键索引，这次查询成本可以忽略。

    【为什么所有失败都回同一句话】
        如果"用户不存在"回 404、"密码错"回 400、"token 过期"回 401，
        攻击者就能靠状态码差异探测"这个用户是否存在"。
        统一成 401 + 同一句提示，不泄露任何信息。
        前端只需要记住一件事：收到 401 就跳登录页。
    """
    # 第 1 步：有没有 token
    if credentials is None or not credentials.credentials:
        raise CREDENTIALS_EXCEPTION

    # 第 2 步：验签 + 验过期
    try:
        payload = jwt.decode(
            credentials.credentials,
            SECRET_KEY,
            algorithms=[ALGORITHM],   # 必须显式指定，否则有算法混淆攻击风险
        )
    except jwt.ExpiredSignatureError:
        # 单独捕获过期，方便以后改成"返回 401 + 特定 code 让前端自动刷新"
        raise CREDENTIALS_EXCEPTION
    except jwt.InvalidTokenError:
        # 签名不对、格式不对、被篡改，都归到这里
        raise CREDENTIALS_EXCEPTION

    # 取用户 id。sub 是字符串，要转回 int
    raw_id = payload.get("sub")
    try:
        user_id = int(raw_id)
    except (TypeError, ValueError):
        # token 是我们自己签的，正常不会走到这里；
        # 万一有人拿别的系统的 token 来试，这里兜住
        raise CREDENTIALS_EXCEPTION

    # 第 3 步：用户还在不在
    user = db.get(User, user_id)     # get 按主键查，走索引，最快的方式
    if user is None:
        raise CREDENTIALS_EXCEPTION

    # 第 4 步：是否被停用
    if not user.is_active:
        raise CREDENTIALS_EXCEPTION

    return user