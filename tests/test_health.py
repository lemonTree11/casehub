"""
tests/test_health.py —— 第一条测试：证明"测试地基"通了。

【为什么第一条先测健康检查？】
    它是最简单、最不可能失败的接口（不连库、不写数据）。
    先让这条通过，等于确认了三件事：
        1. app 能被正常导入（没有循环依赖、没有语法错）
        2. TestClient 能把请求送进 app（路由装配没问题）
        3. 返回结构符合预期（JSON 解析正常）
    地基不稳的时候，越简单的测试越能快速定位问题。
"""


def test_health_returns_ok(client):
    """GET /api/health 应该返回 200，且 status 为 ok。"""
    r = client.get("/api/health")

    assert r.status_code == 200          # 断言 1：HTTP 状态码是 200
    assert r.json()["status"] == "ok"    # 断言 2：响应体里的 status 字段


def test_health_service_name(client):
    """
    service 字段必须叫 casehub。

    这条不是为了挑刺，而是为了防"端口被别的服务占了"这种事故：
    真出问题时，这个字段能立刻告诉你"8000 上跑的不是我的项目"。
    """
    r = client.get("/api/health")
    assert r.json()["service"] == "casehub"


def test_root_page_served(client):
    """根路径 / 应该返回前端页面（HTML），而不是 404。"""
    r = client.get("/")

    assert r.status_code == 200
    # 前端页面必然含 Vue 的挂载点，用它判断"返回的确实是页面而不是别的东西"
    assert 'id="app"' in r.text


def test_database_is_isolated():
    """
    验证数据库隔离真的生效了。

    这条测试本身就是 conftest.py 里那个"安全阀"的加强版：
    它会把当前实际连接的库地址打印出来，肉眼可见是临时目录，
    而不是 D:\\projects\\casehub\\casehub.db。
    """
    from app.database import engine

    url = str(engine.url)
    assert "casehub_test_" in url, f"测试库没生效，当前指向：{url}"
