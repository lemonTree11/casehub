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
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="casehub_test_"))   # 系统临时目录下新建唯一文件夹
_TEST_DB = _TMP_ROOT / "test.db"

# as_posix() 把 Windows 的反斜杠 \ 换成正斜杠 /，
# 因为 SQLAlchemy 的连接串里反斜杠会被当转义符，容易出怪问题。
os.environ["CASEHUB_DATABASE_URL"] = "sqlite:///" + _TEST_DB.as_posix()

# ---- 到这里环境变量已经设好，现在才允许导入 app ----
# noqa: E402 是告诉代码检查工具"我知道 import 不在文件开头，别报警"
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


# ============================================================
# 安全阀：万一隔离没生效，宁可让测试直接报错，也不能去动生产库
# ============================================================
# 这是"防呆"设计。隔离逻辑本身可能有 bug（比如环境变量名拼错），
# 一旦失效，后面的测试就会在你真实的 casehub.db 上增删数据。
# 加这一道检查，失效时会立刻抛异常，测试根本跑不起来 —— 比默默污染数据好一万倍。
if "casehub_test_" not in str(engine.url):
    raise RuntimeError(
        f"测试数据库没有生效！当前 engine 指向：{engine.url}\n"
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

    速度说明：SQLite 删建四张空表是毫秒级，几十个测试也感觉不到慢。
    换成 MySQL 时这套做法会明显变慢，那时一般改用"事务回滚"方案。
    """
    Base.metadata.drop_all(bind=engine)     # 清空结构，顺带清空数据
    Base.metadata.create_all(bind=engine)   # 按 models.py 重新建四张表
    yield                                   # yield 前面的代码 = 测试前，后面 = 测试后（这里不需要收拾）


# ============================================================
# fixture 2：假浏览器 client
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
    """
    with TestClient(app) as c:
        yield c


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
    """
    engine.dispose()   # 关掉所有连接，释放 .db 文件句柄

    for attempt in range(5):
        try:
            shutil.rmtree(_TMP_ROOT)   # 这次不吞异常，删不掉就抛出来
            return
        except OSError:
            time.sleep(0.2)            # 等 0.2 秒再试，最多试 5 次

    # 5 次都失败就放弃，但不再静默 —— 至少让人知道临时目录没清理干净
    print(f"\n[警告] 临时测试库未能删除，可手动清理：{_TMP_ROOT}")
