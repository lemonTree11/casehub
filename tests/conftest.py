"""
tests/conftest.py —— 自动化测试的"公共地基"。

【pytest 会自动加载这个文件】
    只要文件名叫 conftest.py 且放在 tests 目录下，pytest 每次开跑前都会先执行它，
    你不需要在任何测试文件里 import。这是 pytest 的约定，也是它比 unittest 省事的地方。

【这个文件只干三件事】
    1. 数据库隔离：把库地址指到一个临时目录，测试绝不碰你的 casehub.db
    2. client fixture：每个测试拿到一个"假浏览器"，可以直接发 HTTP 请求打接口
    3. clean_db fixture：每个测试开始前把表清空重建，测试之间互不影响

【fixture 是什么】
    可以理解成"测试的准备工作"。测试函数只要在参数里写上 fixture 名字，
    pytest 就会在跑这个测试前自动把东西准备好、塞进来，跑完自动收拾。
    这和 FastAPI 的 Depends 是同一个思路：你不负责造对象，只负责声明"我需要它"。
"""

import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest

# ============================================================
# 第 1 件事：把数据库指到临时目录
# ============================================================
# 【为什么必须放在 import app 之前？】
#    app/database.py 在"被导入的那一刻"就会读环境变量、
#    生成 engine（数据库引擎）。导入完之后再改环境变量已经来不及了。
#    所以这几行必须写在文件最顶上，在所有 from app... import 之前。
#
# 【为什么不用内存库 ":memory:"？】
#    内存库听着更干净，但它在 SQLite 里有个坑：每个连接都是一个独立的空库，
#    create_all 建的表在另一个连接里看不到。用临时文件最省事，跑完删掉就行。
#
# 【两种模式：默认 SQLite 临时库，也可以用环境变量换成 MySQL】
#    默认（什么都不设）：
#        pytest  → 自动建一个临时 SQLite 文件，跑完删掉，最适合日常开发
#    想验证 MySQL 兼容性时：
#        $env:CASEHUB_TEST_DATABASE_URL="mysql+pymysql://用户:密码@127.0.0.1:3306/casehub_test"
#        pytest
#    此时 conftest 不再造临时目录，而是直接用你给的库 —— **库名里必须带 test**，
#    下面那道安全阀会检查，防止把测试数据写进真正的业务库。
#
#    【为什么这件事值得单独做一个开关】
#        日常开发用 SQLite 更快（毫秒级建表、不用起服务）；
#        但"换 MySQL 会不会炸"这个问题，只有真的在 MySQL 上跑一遍测试才能回答。
#        把两种模式做成一个环境变量，改库这件事就变成了"跑一次 pytest"。
_TEST_URL = os.environ.get("CASEHUB_TEST_DATABASE_URL")
if _TEST_URL:
    # 外部指定的库（通常是 MySQL）。不建临时目录，也不在结束时删库
    _TMP_ROOT = None
    os.environ["CASEHUB_DATABASE_URL"] = _TEST_URL
else:
    _TMP_ROOT = Path(tempfile.mkdtemp(prefix="casehub_test_"))   # 系统临时目录下新建唯一文件夹
    _TEST_DB = _TMP_ROOT / "test.db"

    # as_posix() 把 Windows 的反斜杠 \ 换成正斜杠 /，
    # 因为 SQLAlchemy 的连接串里反斜杠会被当转义符，容易出怪问题。
    os.environ["CASEHUB_DATABASE_URL"] = "sqlite:///" + _TEST_DB.as_posix()

# bcrypt 代价因子降到 4（生产默认 12）。同样是 import 前必须设好。
# 理由：每条测试都要登录一次做密码校验，rounds=12 一次 0.2 秒，
# 上百条测试光校验就几十秒。降到 4 快 256 倍，且哈希格式不变、断言照旧。
# 只影响"新算出来的哈希"，生产库里已有的 12-轮哈希验起来依然正常。
os.environ.setdefault("CASEHUB_BCRYPT_ROUNDS", "4")

# ---- 到这里环境变量已经设好，现在才允许导入 app ----
# noqa: E402 是告诉代码检查工具"我知道 import 不在文件开头，别报警"
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.routers.auth import DEFAULT_ADMIN_PASSWORD, DEFAULT_ADMIN_USERNAME, ensure_default_admin  # noqa: E402


# ============================================================
# 安全阀：万一隔离没生效，宁可让测试直接报错，也不能去动生产库
# ============================================================
# 这是"防呆"设计。隔离逻辑本身可能有 bug（比如环境变量名拼错），
# 一旦失效，后面的测试就会在你真实的 casehub.db / casehub 库上增删数据。
# 加这一道检查，失效时会立刻抛异常，测试根本跑不起来 —— 比默默污染数据好一万倍。
#
# 两种模式各有一条判据：
#   临时 SQLite 模式 → 连接串里必须出现 casehub_test_（那是 mkdtemp 生成的前缀）
#   外部指定模式     → 连接串里的库名必须带 test（如 casehub_test），
#                      挡住"手滑把 CASEHUB_TEST_DATABASE_URL 指向了生产库"这种情况
_ENGINE_URL_STR = str(engine.url)
if _TMP_ROOT is None:
    if "test" not in _ENGINE_URL_STR.lower():
        raise RuntimeError(
            f"外部测试库的库名里必须包含 test！当前 engine 指向：{_ENGINE_URL_STR}\n"
            "为防止污染业务库，测试已中止。请把库名改成 casehub_test 之类。"
        )
elif "casehub_test_" not in _ENGINE_URL_STR:
    raise RuntimeError(
        f"测试数据库没有生效！当前 engine 指向：{_ENGINE_URL_STR}\n"
        "为防止污染生产库 casehub.db，测试已中止。"
    )


# ============================================================
# fixture 1：每个测试前重建表（autouse=True 表示不用写参数也会自动生效）
# ============================================================
@pytest.fixture(autouse=True)
def clean_db():
    """
    测试之间互不干扰的关键。

    做法：每个测试开始前，先把所有表删掉再重新建（drop_all + create_all）。
    这样第 2 个测试永远看不到第 1 个测试留下的数据，
    不用去猜"上一个测试到底插了几条"。

    速度说明：SQLite 删建五张空表是毫秒级，几十个测试也感觉不到慢。
    换成 MySQL 时这套做法会明显变慢，那时一般改用"事务回滚"方案。

    【为什么要再调一次 ensure_default_admin】
        drop_all 会把 users 表也删掉，默认管理员跟着没了。
        后面的 client 要向 /api/auth/login 要 token，库里没人就登不进去。
        所以每次重建表之后立刻补一个 admin，保证"每个测试都能登录"。
    """
    Base.metadata.drop_all(bind=engine)     # 清空结构，顺带清空数据
    Base.metadata.create_all(bind=engine)   # 按 models.py 重新建五张表
    ensure_default_admin()                  # 重建默认管理员（幂等）
    yield                                   # yield 前面的代码 = 测试前，后面 = 测试后（这里不需要收拾）


# ============================================================
# fixture 2：假浏览器 client（**已登录**）
# ============================================================
@pytest.fixture
def client():
    """
    TestClient 是 Starlette 提供的"进程内测试客户端"。

    它不会真的去开一个服务器、监听 8000 端口，而是把请求直接递进 app，
    相当于"跳过了网络这一层"。好处是快（毫秒级）、不用管端口占用、
    不需要先启动 uvicorn。

    用法：
        def test_xxx(client):
            r = client.get("/api/health")
            assert r.status_code == 200

    【with 的作用】
        用 with 进入时会走一遍 app 的启动流程，退出时走一遍关闭流程，
        保证和真实运行时行为一致（比如未来加了 startup 钩子也不会漏测）。

    【加了鉴权后为什么要先登录】
        三个业务路由现在都要求 token，不带头一律 401。
        但已有 164 条测试全是"拿 client 直接请求业务接口"的写法，
        如果改签名去传 token，等于把几十个文件全改一遍 —— 纯噪音。

        这里的做法：建好 client 后先登录一次，把 Authorization 写进
        client 的默认请求头。之后所有 client.get/post 都自动带上 token，
        现有测试一个字都不用改。

        c.headers.update(...) 改的是这个 TestClient 实例的默认头，
        只影响本 fixture 返回的这一个 client，不会污染全局，也不会跨测试残留
        （每个测试都会新建一个 TestClient）。
    """
    with TestClient(app) as c:
        r = c.post(
            "/api/auth/login",
            json={"username": DEFAULT_ADMIN_USERNAME, "password": DEFAULT_ADMIN_PASSWORD},
        )
        assert r.status_code == 200, f"测试夹具登录失败：{r.status_code} {r.text}"
        token = r.json()["access_token"]
        c.headers.update({"Authorization": f"Bearer {token}"})
        yield c


# ============================================================
# fixture 2.5：**未登录**的 client（专测 401）
# ============================================================
@pytest.fixture
def anon_client():
    """
    跟 client 完全一样，但**不带 token**。

    用途：验证"没登录就进不来"。这类测试是守卫型测试 ——
    功能测试只能证明"能进去"，证明不了"别人进不来"。

    用法：
        def test_projects_requires_auth(anon_client):
            assert anon_client.get("/api/projects").status_code == 401
    """
    with TestClient(app) as c:
        yield c


# ============================================================
# fixture 3：直接操作数据库（造数据 / 查表用）
# ============================================================
@pytest.fixture
def db():
    """
    给测试一个真实的数据库会话，用它可以绕过接口直接读写表。

    【什么时候需要它】
        打比方：要测"删用例会不会连带删执行记录"，
        前提是库里得先有一条执行记录。
        但造这条记录的正常方式是调执行接口 —— 那会真的发网络请求，慢且不稳。

        这时候直接往表里写一条最省事：
            db.add(Execution(case_id=..., passed=False))
            db.commit()

    【它和 client 的区别】
        client 走接口，等于"用户视角"，用来验证被测试的行为；
        db 走数据库，等于"上帝视角"，用来准备前提、检查副作用。
        两者共用同一个测试库（同一个 engine），所以互相看得到对方写的数据。

    【注意】
        不要在测试里用 db 去"验证"接口的行为 ——
        那等于绕过接口自己证明自己。db 只用来准备数据和做最后的事实核查。
    """
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


# ============================================================
# 收尾：整个测试跑完后，删掉临时数据库文件夹
# ============================================================
def pytest_sessionfinish(session, exitstatus):
    """
    pytest 内置的钩子：所有测试结束后调用一次，负责把临时库删干净。

    【这里踩过一个真实的坑，值得记下来】
    第一版只写了一句 shutil.rmtree(..., ignore_errors=True)，
    结果每次跑完都在临时目录留下一个 test.db 删不掉。
    原因是：SQLAlchemy 的 engine 内部有"连接池"，测试结束时连接还没关，
    Windows 会锁住这个 .db 文件，删除请求直接被拒绝。
    Linux 允许删"正被打开的文件"，所以同样的代码在 Linux 上看不出问题 ——
    这属于典型的"本地好好的、换台机器就出鬼"的那类坑。

    解决办法两步：
        1. engine.dispose()  —— 主动关掉连接池里的所有连接，释放句柄
        2. 加几次重试       —— Windows 释放句柄有几十毫秒延迟，删早了还是会失败

    【外部 MySQL 模式下不删任何东西】
        那种模式下 _TMP_ROOT 是 None，库是你自己建的。
        conftest 只负责 dispose 连接，不碰库 —— 删库这种事不该由测试脚本偷偷干。
        库里会留下 5 张空表，下次跑测试会先 drop 再 create，无害。
    """
    engine.dispose()   # 关掉所有连接，释放 .db 文件句柄

    if _TMP_ROOT is None:
        return          # 外部库：不删

    for attempt in range(5):
        try:
            shutil.rmtree(_TMP_ROOT)   # 这次不吞异常，删不掉就抛出来
            return
        except OSError:
            time.sleep(0.2)            # 等 0.2 秒再试，最多试 5 次

    # 5 次都失败就放弃，但不再静默 —— 至少让人知道临时目录没清理干净
    print(f"\n[警告] 临时测试库未能删除，可手动清理：{_TMP_ROOT}")
