"""
tests/test_execute.py —— 执行接口与执行历史测试。

覆盖两个接口：
    POST /api/cases/{case_id}/execute    跑一次，结果落库
    GET  /api/cases/{case_id}/executions 查历史

【这个文件的核心手法：替换执行器】
    执行接口内部会调用 app/runner.py 的 execute_case —— 那是真发 HTTP 请求。
    测试里绝对不能让它真的发出去，原因：
        1. 慢         —— 每个测试等几十毫秒到十秒（超时）
        2. 不稳定     —— 被测服务挂了测试就红，和你改的代码没关系
        3. 造不出场景 —— 想让服务器返回 500？想让它超时？做不到

    所以把 cases 模块里那个 run_case 换成一个假函数：
        你调它，它不联网，直接返回一个"我编好的结果"。

【为什么替换的是 app.routers.cases.run_case，而不是 app.runner.execute_case】
    cases.py 里写的是：
        from ..runner import execute_case as run_case
    这是"导入时就绑定了引用"，之后 cases 模块里的 run_case 是它自己的一个名字，
    和 app.runner.execute_case 已经没有关系了。
    所以改 app.runner.execute_case 对 cases 无效 —— 必须改 cases 里的那个名字。

    这是 Python 里一个非常经典的坑（叫"导入绑定"），
    面试问到 mock 的时候经常被考到。
"""

import itertools

import pytest

from app.models import Execution

# 用来给"每次新建的项目"生成不重名的后缀，见 _create_case 的说明
_project_seq = itertools.count(1)


# ============================================================
# 替身：假的执行器
# ============================================================
@pytest.fixture
def fake_run(monkeypatch):
    """
    把 cases 路由里的 run_case 换成假的。

    返回一个列表，测试可以通过它检查"执行器被怎么调用了"：
        fake_run[0]["case"]          被执行的用例对象
        fake_run[0]["base_url"]      传进去的环境地址
        fake_run[0]["common_headers"] 传进去的环境公共头

    【为什么要记录这些】
        执行接口的职责不只是"调执行器"，还包括"把环境正确地传下去"。
        传错了 base_url，用例就会打到错误的服务器 ——
        这个 bug 在返回体里看不出来（返回的还是"通过"），
        只能通过检查"传给执行器的参数"才能发现。
    """
    calls: list[dict] = []

    def fake_execute(case, base_url=None, common_headers=None):
        calls.append({"case": case, "base_url": base_url, "common_headers": common_headers})
        # 返回值必须包含 cases.py 用到的每一个键，少一个就 KeyError
        return {
            "case_id": case.id,
            "passed": True,
            "reason": "全部断言通过",
            "expected_status": case.expected_status,
            "actual_status": case.expected_status,
            "elapsed_ms": 12,
            "response_body": '{"ok": true}',
            "error": None,
        }

    monkeypatch.setattr("app.routers.cases.run_case", fake_execute)
    return calls


@pytest.fixture
def failing_run(monkeypatch):
    """另一个替身：模拟执行失败（状态码不符），用来验证失败结果也能正确落库。"""
    calls: list[dict] = []

    def fake_execute(case, base_url=None, common_headers=None):
        calls.append({"case": case, "base_url": base_url, "common_headers": common_headers})
        return {
            "case_id": case.id,
            "passed": False,
            "reason": "状态码不符：期望 200，实际 500",
            "expected_status": case.expected_status,
            "actual_status": 500,
            "elapsed_ms": 88,
            "response_body": "Internal Server Error",
            "error": None,
        }

    monkeypatch.setattr("app.routers.cases.run_case", fake_execute)
    return calls


def _create_case(client, **overrides) -> dict:
    """
    建项目 + 用例，返回用例响应体。

    【项目名为什么要带序号】
        一个测试里可能建好几条用例（比如"查 A 的历史不能串到 B"那条）。
        项目名是唯一的，每次都叫"执行测试项目"的话，
        第二次建就会撞 409，拿不到 id，测试直接报 KeyError。

        用模块级计数器保证每次名字都不一样。
        计数器跨测试递增也没关系 —— 每个测试的库都是新建的，
        名字不同只会让数据看起来更清楚。
    """
    pid = client.post(
        "/api/projects", json={"name": f"执行测试项目-{next(_project_seq)}"}
    ).json()["id"]
    payload = {"project_id": pid, "title": "待执行用例", "url": "/ping"}
    payload.update(overrides)
    r = client.post("/api/cases", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _create_env(client, name: str, base_url: str, is_default: bool = False, headers: str = "{}") -> dict:
    """走接口建一个环境，返回响应体。执行类测试基本都要先有个环境才有 base_url。"""
    r = client.post(
        "/api/environments",
        json={"name": name, "base_url": base_url, "is_default": is_default, "headers": headers},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ============================================================
# 一、执行：环境的选择
# ============================================================
def test_execute_uses_default_environment(client, fake_run):
    """
    不传 env_id 时，自动用"默认环境"，并且把它的地址和头传给执行器。

    【这条是本文件最重要的之一】
        它验证的不只是"返回了 200"，而是"环境真的接上了"。
        环境功能存在的全部意义就是"让用例不用写域名"，
        如果这里没把 base_url 传下去，用例的 /ping 根本发不出去 ——
        但返回体照样是"通过"（因为执行器是假的），
        光看响应根本发现不了。
        所以必须断言 fake_run[0]["base_url"]。
    """
    env = _create_env(
        client, "本地", "http://127.0.0.1:8000", is_default=True, headers='{"X-Env": "local"}'
    )
    case = _create_case(client, url="/api/health")

    r = client.post(f"/api/cases/{case['id']}/execute")

    assert r.status_code == 200
    data = r.json()
    assert data["env_id"] == env["id"]
    assert data["env_name"] == "本地"

    # 关键：环境真的传给了执行器
    assert fake_run[0]["base_url"] == "http://127.0.0.1:8000"
    assert fake_run[0]["common_headers"] == '{"X-Env": "local"}'


def test_execute_with_explicit_env_id(client, fake_run):
    """
    传了 env_id 就用指定的那个，即使它不是默认环境。

    这是"切环境"功能的代码层验证：
        同一条用例，env_id=1 打本地、env_id=2 打预发。
    """
    _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    env_pre = _create_env(client, "预发", "http://pre.example.com", is_default=False)
    case = _create_case(client)

    r = client.post(f"/api/cases/{case['id']}/execute?env_id={env_pre['id']}")

    assert r.status_code == 200
    assert r.json()["env_name"] == "预发"
    assert fake_run[0]["base_url"] == "http://pre.example.com"


def test_execute_with_missing_env_id(client, fake_run):
    """
    传了一个不存在的 env_id，必须 404，不能悄悄降级成默认环境。

    【为什么不降级】
        environments.py 的注释里写得很清楚：
        "这里不悄悄降级成'没有环境'，否则用户会以为在用 A 环境，
        实际什么都没用，很难排查。"

        同样的道理：用户明确说了"用 5 号环境"，
        5 号不存在就应该报错。悄悄换成默认环境的话，
        用户以为在打预发，实际打的是本地，测出来的结论全是错的。
    """
    _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    case = _create_case(client)

    r = client.post(f"/api/cases/{case['id']}/execute?env_id=9999")

    assert r.status_code == 404
    assert "环境" in r.json()["detail"]
    # 执行器一次都不该被调用
    assert fake_run == []


def test_execute_without_any_environment(client, fake_run):
    """
    一个环境都没配时，env_id 为 None、base_url 为 None，执行照常进行。

    【为什么允许没有环境】
        用例如果写的是完整地址（https://api.xxx.com/ping），
        根本不需要环境。强制要求配环境才能执行，反而挡住了这种用法。

        此时 env_name 是空字符串而不是 None，因为数据库里那列是
        String(100) 且 default=""，不是 nullable。这个细节接口层要照顾到。
    """
    case = _create_case(client, url="https://api.github.com/zen")

    r = client.post(f"/api/cases/{case['id']}/execute")

    assert r.status_code == 200
    data = r.json()
    assert data["env_id"] is None
    assert data["env_name"] == ""

    assert fake_run[0]["base_url"] is None
    assert fake_run[0]["common_headers"] is None


def test_execute_case_not_found(client, fake_run):
    """用例不存在时 404，执行器不该被调用。"""
    r = client.post("/api/cases/9999/execute")

    assert r.status_code == 404
    assert fake_run == []


# ============================================================
# 二、执行：结果落库
# ============================================================
def test_execute_persists_result(client, db, fake_run):
    """
    执行完必须写一条 executions 记录，字段和执行器返回的一致。

    【为什么要专门验证"落库"】
        接口返回 200 只能说明"这次请求成功"。
        如果实现里忘了 db.add/commit，
        返回值照样是漂亮的 JSON，但执行历史里一条都没有 ——
        统计页的通过率永远是 0，用户会以为测试全挂了。

        这条测试用 db fixture 直接查库，绕开接口做事实核查。
    """
    env = _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    case = _create_case(client, expected_status=200)

    client.post(f"/api/cases/{case['id']}/execute")

    rows = db.query(Execution).all()
    assert len(rows) == 1

    record = rows[0]
    assert record.case_id == case["id"]
    assert record.env_id == env["id"]
    assert record.env_name == "本地"
    assert record.passed is True
    assert record.actual_status == 200
    assert record.elapsed_ms == 12
    assert record.response_body == '{"ok": true}'
    assert record.error is None
    assert record.executed_at is not None


def test_execute_failure_still_persisted(client, db, failing_run):
    """
    执行失败（断言不过）也是一条正常记录，必须落库，且 passed=False。

    【这条容易被误解】
        "执行失败"和"接口调用失败"是两件事：
            执行失败 → 这是测试的**正常产出**，要记下来，HTTP 200
            接口调用失败 → 比如用例 id 不存在，才返回 4xx/5xx

        一条用例跑挂了，业务上完全正常（本来就该发现失败）。
        所以这里断言的是"落库且 passed=False"，而不是"返回 4xx"。
    """
    _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    case = _create_case(client)

    r = client.post(f"/api/cases/{case['id']}/execute")

    assert r.status_code == 200
    assert r.json()["passed"] is False
    assert r.json()["actual_status"] == 500

    record = db.query(Execution).one()
    assert record.passed is False
    assert record.actual_status == 500
    assert "状态码不符" in record.reason


def test_execute_response_shape(client, fake_run):
    """
    返回体的字段结构要和 ExecutionOut 一致（前端直接拿它渲染）。

    这里只挑几个关键字段检查，不逐个列举 ——
    字段全集由 Pydantic 的 response_model 保证，
    如果真的少了一个，FastAPI 会在序列化时报错，测试自然就红了。
    """
    _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    case = _create_case(client)

    data = client.post(f"/api/cases/{case['id']}/execute").json()

    for key in (
        "id", "case_id", "env_id", "env_name", "passed", "reason",
        "expected_status", "actual_status", "elapsed_ms",
        "response_body", "error", "executed_at",
    ):
        assert key in data, f"返回体缺少字段 {key}"


# ============================================================
# 三、执行历史
# ============================================================
def test_executions_empty(client):
    """从没跑过的用例，历史是空列表。"""
    case = _create_case(client)

    r = client.get(f"/api/cases/{case['id']}/executions")

    assert r.status_code == 200
    assert r.json() == []


def test_executions_case_not_found(client):
    """
    查一个不存在用例的执行历史：404。

    为什么要 404 而不是"返回空数组"：
        空数组会被前端理解成"这条用例还没跑过"，而实际是"这条用例不存在"。
        两种情况下用户该做的事完全不同（前者去点执行，后者去刷新列表）。
    """
    r = client.get("/api/cases/9999/executions")

    assert r.status_code == 404


def test_executions_newest_first(client, db):
    """
    历史按 id 倒序：最近一次排最前面。

    【为什么这个顺序很重要】
        前端"执行"标签页默认展示最近一次结果。
        如果按升序返回，用户看到的永远是最早那一次 ——
        改了 BUG 之后再跑，页面还显示上周的失败，会让人怀疑人生。
    """
    case = _create_case(client)

    for i in range(3):
        db.add(
            Execution(
                case_id=case["id"],
                env_name=f"环境{i}",
                passed=True,
                reason="全部断言通过",
                expected_status=200,
                actual_status=200,
                elapsed_ms=10 + i,
            )
        )
    db.commit()

    data = client.get(f"/api/cases/{case['id']}/executions").json()

    assert [e["env_name"] for e in data] == ["环境2", "环境1", "环境0"]


def test_executions_limit(client, db):
    """limit 参数生效：只要最近 N 条。"""
    case = _create_case(client)

    for i in range(5):
        db.add(
            Execution(case_id=case["id"], passed=True, expected_status=200, actual_status=200)
        )
    db.commit()

    data = client.get(f"/api/cases/{case['id']}/executions?limit=2").json()

    assert len(data) == 2


def test_executions_limit_bounds(client):
    """
    limit 有上下限：小于 1 或大于 100 都直接 422。

    【为什么要设上限】
        没有上限的话，一个 limit=999999 的请求就能把整张表读进内存，
        服务瞬间卡死。这是最廉价的一种"自我 DoS"。
        参数校验在进函数前就把这类请求挡掉了，连数据库都不用碰。
    """
    case = _create_case(client)

    assert client.get(f"/api/cases/{case['id']}/executions?limit=0").status_code == 422
    assert client.get(f"/api/cases/{case['id']}/executions?limit=101").status_code == 422
    # 边界值本身是合法的
    assert client.get(f"/api/cases/{case['id']}/executions?limit=1").status_code == 200
    assert client.get(f"/api/cases/{case['id']}/executions?limit=100").status_code == 200


def test_executions_only_returns_own_records(client, db):
    """
    查 A 用例的历史，不能串到 B 用例的记录。

    【这个 bug 的形态】
        where 条件写错（比如漏了 case_id）时，
        每个用例的"历史"里都会显示全库所有执行记录 ——
        看起来数据很丰富，实际全是别人的。
        单条用例的测试发现不了，必须造两条用例交叉验证。
    """
    case_a = _create_case(client, title="用例A")
    case_b = _create_case(client, title="用例B")

    db.add(Execution(case_id=case_a["id"], env_name="A的记录", passed=True))
    db.add(Execution(case_id=case_b["id"], env_name="B的记录", passed=True))
    db.commit()

    data_a = client.get(f"/api/cases/{case_a['id']}/executions").json()

    assert len(data_a) == 1
    assert data_a[0]["env_name"] == "A的记录"