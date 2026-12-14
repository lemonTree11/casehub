"""
tests/test_batch_run.py —— 批量执行接口测试：POST /api/projects/{id}/run

【这个接口和其他接口的本质区别】
    别的接口改的是"一条数据"，它跑的是"一个项目下的所有用例"，
    然后把 N 条执行记录一次性写进库。

    它有三个容易出错、且难以手工发现的地方：
        1. 用例顺序 —— 结果按 id 升序，前端要和列表对得上
        2. 一次性提交 —— 中途出错不能只写一半（否则通过率失真）
        3. 环境传递 —— 和单条执行用的是同一套规则，但代码是另写的

【和 test_execute.py 一样，执行器要换成假的】
    这里一次要跑 N 条，真发请求的话测试会慢到没法用。
    替换的是 app.routers.projects.run_case（注意是 projects，不是 cases）。
"""

import itertools

import pytest

from app.models import Execution

_project_seq = itertools.count(1)


@pytest.fixture
def fake_run(monkeypatch):
    """
    替换 projects 路由里的执行器。

    支持指定"哪些用例要失败"，用来造混合结果（pass/fail 都有）。
    返回的列表记录每次调用的参数，测试可以反查"环境传对了没有"。
    """

    def _install(failing_titles=()):
        calls: list[dict] = []

        def fake_execute(case, base_url=None, common_headers=None):
            calls.append(
                {"title": case.title, "base_url": base_url, "common_headers": common_headers}
            )
            passed = case.title not in failing_titles
            return {
                "case_id": case.id,
                "passed": passed,
                "reason": "全部断言通过" if passed else "状态码不符：期望 200，实际 500",
                "expected_status": case.expected_status,
                "actual_status": case.expected_status if passed else 500,
                "elapsed_ms": 15,
                "response_body": "ok" if passed else "error",
                "error": None,
            }

        monkeypatch.setattr("app.routers.projects.run_case", fake_execute)
        return calls

    return _install


def _make_project(client, n_cases: int, titles=None) -> tuple[dict, list[dict]]:
    """建一个项目 + n 条用例，返回（项目, 用例列表）。"""
    project = client.post(
        "/api/projects", json={"name": f"批量项目-{next(_project_seq)}"}
    ).json()

    cases = []
    for i in range(n_cases):
        title = titles[i] if titles else f"用例{i}"
        r = client.post(
            "/api/cases",
            json={"project_id": project["id"], "title": title, "url": f"/api/x{i}"},
        )
        assert r.status_code == 201, r.text
        cases.append(r.json())

    return project, cases


def _make_env(client, name: str, base_url: str, is_default: bool = False, headers: str = "{}") -> dict:
    r = client.post(
        "/api/environments",
        json={"name": name, "base_url": base_url, "is_default": is_default, "headers": headers},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ============================================================
# 一、基本流程
# ============================================================
def test_run_project_not_found(client, fake_run):
    """项目不存在返回 404。"""
    calls = fake_run()

    r = client.post("/api/projects/9999/run")

    assert r.status_code == 404
    assert calls == []


def test_run_empty_project(client, fake_run):
    """
    空项目也能跑，返回 total=0 而不是报错。

    【为什么这是对的】
        "跑一个还没写用例的项目"是合法操作，不是错误。
        就像一个空文件夹点"全部播放"，结果应该是"0 个文件"，
        而不是弹一个错误窗。

        前端拿到 total=0 可以显示"这个项目还没有用例"，
        体验比一个红色报错好得多。
    """
    calls = fake_run()
    project, _ = _make_project(client, 0)

    r = client.post(f"/api/projects/{project['id']}/run")

    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 0
    assert data["passed"] == 0
    assert data["failed"] == 0
    assert data["results"] == []
    assert calls == []


def test_run_all_cases_in_id_order(client, fake_run):
    """
    项目下所有用例都要跑到，并且结果按用例 id 升序。

    【为什么顺序要固定】
        结果列表是给用户看的，也会和用例列表对照。
        顺序随机的话，每次跑完对起来都费劲，
        也看不出"哪条从来不跑"。
    """
    fake_run()
    project, cases = _make_project(client, 3)

    data = client.post(f"/api/projects/{project['id']}/run").json()

    assert data["total"] == 3
    assert [r["case_id"] for r in data["results"]] == [c["id"] for c in cases]


def test_run_summary_counts(client, fake_run):
    """
    汇总数字要对：total / passed / failed 三者自洽。

    【这条测的是"算术"】
        passed + failed == total 这个关系看起来显然，
        但实现里 passed 是用 sum(1 for r in results if r.passed) 算的，
        failed 是 len(results) - passed。
        如果有人手滑把 failed 写成 sum(1 for r in results if not r.passed)，
        在结果里混进 None 时两个数就会对不上。断言这个等式能兜住。
    """
    fake_run(failing_titles={"用例1"})
    project, _ = _make_project(client, 3, titles=["用例0", "用例1", "用例2"])

    data = client.post(f"/api/projects/{project['id']}/run").json()

    assert data["total"] == 3
    assert data["passed"] == 2
    assert data["failed"] == 1
    assert data["passed"] + data["failed"] == data["total"]


# ============================================================
# 二、环境传递
# ============================================================
def test_run_uses_default_environment(client, fake_run):
    """不传 env_id 时用默认环境，并把它的地址和头传给每一条用例。"""
    calls = fake_run()
    _make_env(client, "本地", "http://127.0.0.1:8000", is_default=True, headers='{"X-Env": "local"}')
    project, _ = _make_project(client, 2)

    data = client.post(f"/api/projects/{project['id']}/run").json()

    assert data["env_name"] == "本地"
    # 两条用例，每次都该收到同一个 base_url
    assert len(calls) == 2
    assert all(c["base_url"] == "http://127.0.0.1:8000" for c in calls)
    assert all(c["common_headers"] == '{"X-Env": "local"}' for c in calls)


def test_run_with_explicit_env(client, fake_run):
    """传了 env_id 就用指定的，覆盖默认环境。"""
    calls = fake_run()
    _make_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    env_pre = _make_env(client, "预发", "http://pre.example.com", is_default=False)
    project, _ = _make_project(client, 1)

    data = client.post(f"/api/projects/{project['id']}/run?env_id={env_pre['id']}").json()

    assert data["env_name"] == "预发"
    assert data["env_id"] == env_pre["id"]
    assert calls[0]["base_url"] == "http://pre.example.com"


def test_run_missing_env_rejected(client, fake_run):
    """
    指定的环境不存在时 404，一条用例都不能跑。

    【为什么要在"跑之前"就校验】
        如果先跑完 10 条再发现环境不存在，这 10 条已经发出去了、
        可能已经打到了错误的地方。校验放在最前面是唯一安全的顺序。
    """
    calls = fake_run()
    project, _ = _make_project(client, 2)

    r = client.post(f"/api/projects/{project['id']}/run?env_id=9999")

    assert r.status_code == 404
    assert calls == []


def test_run_without_environment(client, fake_run):
    """一个环境都没配时，base_url 为 None，执行照常进行。"""
    calls = fake_run()
    project, _ = _make_project(client, 1)

    data = client.post(f"/api/projects/{project['id']}/run").json()

    assert data["env_id"] is None
    assert data["env_name"] == ""
    assert calls[0]["base_url"] is None


# ============================================================
# 三、落库
# ============================================================
def test_run_persists_every_execution(client, db, fake_run):
    """
    N 条用例 → 库里必须有 N 条执行记录。

    【这条覆盖的是"一次性 commit"那段】
        projects.py 里是循环里 db.add，循环外 db.commit。
        如果漏了 commit，接口返回正常，但执行历史一条都没有 ——
        通过率永远 0，用户以为全挂了。

        另一种错误：在循环里每条都 commit。
        功能上没错，但 100 条用例就是 100 次事务提交，
        明显更慢。这条测试测不出性能差异，但至少保证"条数对"。
    """
    fake_run(failing_titles={"用例1"})
    project, cases = _make_project(client, 3, titles=["用例0", "用例1", "用例2"])

    client.post(f"/api/projects/{project['id']}/run")

    rows = db.query(Execution).all()
    assert len(rows) == 3
    assert {r.case_id for r in rows} == {c["id"] for c in cases}
    # 状态也落对了：一条失败，两条通过
    assert sum(1 for r in rows if r.passed) == 2


def test_run_records_environment_snapshot(client, db, fake_run):
    """
    执行记录里要存环境的名字快照，而不只是 id。

    环境以后改名字或删掉，历史里仍然显示"当时用的环境"，
    这是 executions 表刻意不设外键的原因（见 models.py 的说明）。
    """
    fake_run()
    _make_env(client, "预发环境", "http://pre.example.com", is_default=True)
    project, _ = _make_project(client, 1)

    client.post(f"/api/projects/{project['id']}/run")

    record = db.query(Execution).one()
    assert record.env_name == "预发环境"


def test_run_only_includes_own_project_cases(client, db, fake_run):
    """
    只跑本项目下的用例，别的项目一条都不能碰。

    【这个 bug 的形态】
        where 条件漏写 project_id 时，点一次"批量执行"，
        把全库所有用例都跑了一遍 —— 生产环境中这等于
        把所有测试请求都打出去，后果很严重。
        单项目测试发现不了，必须造两个项目交叉验证。
    """
    calls = fake_run()
    project_a, cases_a = _make_project(client, 2)
    project_b, cases_b = _make_project(client, 3)

    client.post(f"/api/projects/{project_a['id']}/run")

    assert len(calls) == 2
    assert set(c["title"] for c in calls) == {c["title"] for c in cases_a}

    rows = db.query(Execution).all()
    assert len(rows) == 2
    assert {r.case_id for r in rows} == {c["id"] for c in cases_a}
    assert not ({r.case_id for r in rows} & {c["id"] for c in cases_b})


# ============================================================
# 四、返回结构
# ============================================================
def test_run_summary_shape(client, fake_run):
    """返回体的字段和 RunSummary 一致，results 里每条是 RunCaseResult。"""
    fake_run()
    project, _ = _make_project(client, 1)

    data = client.post(f"/api/projects/{project['id']}/run").json()

    for key in ("project_id", "env_id", "env_name", "total", "passed", "failed", "duration_ms", "results"):
        assert key in data, f"汇总缺少字段 {key}"

    for key in ("case_id", "title", "passed", "actual_status", "elapsed_ms", "error", "reason"):
        assert key in data["results"][0], f"单条结果缺少字段 {key}"

    # 批量结果里刻意不带 response_body —— 100 条用例的完整响应体会让响应包非常大。
    # 要看细节去 /api/cases/{id}/executions 翻单条记录。
    assert "response_body" not in data["results"][0]


def test_run_duration_recorded(client, fake_run):
    """整体耗时是个非负整数（毫秒）。"""
    fake_run()
    project, _ = _make_project(client, 2)

    data = client.post(f"/api/projects/{project['id']}/run").json()

    assert isinstance(data["duration_ms"], int)
    assert data["duration_ms"] >= 0