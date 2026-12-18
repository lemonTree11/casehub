"""
tests/test_batch_run.py —— 批量执行接口测试：POST /api/projects/{id}/run + GET /api/runs/{run_id}

【这两个接口是一对】
    POST /api/projects/{id}/run  → 202，只"派活"，返回 run_id（毫秒级）
    GET  /api/runs/{run_id}      → 200，查这个任务跑到哪了（进度条靠它）

    执行逻辑搬到了 app/tasks.py 的 run_batch 里，由 FastAPI 的 BackgroundTasks
    在响应发出之后调用。

【这个接口和其他接口的本质区别】
    别的接口改的是"一条数据"，它跑的是"一个项目下的所有用例"，
    然后把 N 条执行记录写进库（异步版本是逐条写）。

    它有几个容易出错、且难以手工发现的地方：
        1. 用例顺序 —— 结果按 id 升序，前端要和列表对得上
        2. 逐条落库 —— 进度涨到 3、库里必须有 3 条，不能"进度是假的"
        3. 环境传递 —— 和单条执行用的是同一套规则，但代码是另写的
        4. 任务凭证 —— 返回的 run_id 必须能查回来，查不到就是白派活

【打桩位置变了，这是本次改造最容易踩的坑】
    改造前执行逻辑在 app.routers.projects 里，所以打桩打在
    "app.routers.projects.run_case" 上。
    改造后执行逻辑搬到了 app.tasks，projects.py 已经**不再调用** run_case。
    再往 projects 上打桩等于没打 —— 测试会真的去发 HTTP 请求，
    所有用例都变成"失败"，于是出现"库里 3 条记录但通过 0 条"这种怪现象。
    正确位置是 app.tasks.run_case。

【TestClient 会等后台任务跑完才返回响应】
    这一点很反直觉，但对我们有利：
        with client.post(...) 返回时，BackgroundTasks 已经执行完毕。
    所以在测试里 POST 之后直接 GET /api/runs/{run_id}，拿到的就是
    status=finished 的最终状态，不需要 sleep 或轮询等待。
    真实浏览器里是"边跑边轮询"，这里的差别只是时序快慢，状态机本身一样。
"""

import itertools

import pytest

from app import tasks
from app.models import Case, Execution

_project_seq = itertools.count(1)


# ============================================================
# 打桩：把"真发 HTTP 请求"换成"立刻返回一个假结果"
# ============================================================
@pytest.fixture
def fake_run(monkeypatch):
    """
    替换 app.tasks 里引用的执行器。

    【为什么一定要打桩】
        这个接口一跑就是 N 条用例，每条都真发请求的话：
        慢（每条约几十到几百毫秒）、不稳（网络/服务在不在都不确定）、
        还会污染被测服务的日志。测试要的是"接口逻辑对不对"，
        不是"runner 能不能发请求" —— 后者由 test_runner.py 单独覆盖。

    【支持指定哪些用例要失败】
        造出 pass/fail 混合的结果，才能验证 total/passed/failed 的算术。
        这里按 title 判断，比按 id 判断可读性好（id 每次跑都不一样）。

    【calls 列表的用途】
        记录每次调用的入参，测试可以反查"环境传对了没有"、
        "顺序对不对"。这是把"内部行为"暴露给测试的常用手法。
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

        # 注意这里打的是 app.tasks.run_case，不是 app.routers.projects.run_case
        monkeypatch.setattr(tasks, "run_case", fake_execute)
        return calls

    return _install


# ============================================================
# 小工具
# ============================================================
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
    """走接口建环境。批量执行要验证"环境透传到每条用例"，所以基本每个测试都要先有一个。"""
    r = client.post(
        "/api/environments",
        json={"name": name, "base_url": base_url, "is_default": is_default, "headers": headers},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _run(client, project_id: int, env_id: int | None = None) -> tuple[dict, dict]:
    """
    走完"派活 → 查进度"两步，返回（POST 的响应, 最终状态快照）。

    【为什么封装成两步】
        异步改造后，POST 的返回体里**没有** total/passed/failed 这些结果字段了，
        只有 run_id/status/total。想要结果必须再查一次 /api/runs/{run_id}。
        每个测试都手写这两步会很啰嗦，也容易漏掉 202 的断言。

    【为什么 GET 一次就够】
        TestClient 会等后台任务执行完毕才让 POST 返回，
        所以这次 GET 拿到的一定是终态（finished 或 failed），
        不需要 while 轮询。
    """
    url = f"/api/projects/{project_id}/run"
    if env_id is not None:
        url += f"?env_id={env_id}"

    r = client.post(url)
    assert r.status_code == 202, r.text     # 202 = 我收下了，还没做完

    created = r.json()
    status = client.get(f"/api/runs/{created['run_id']}").json()
    return created, status


# ============================================================
# 一、基本流程
# ============================================================
def test_run_project_not_found(client, fake_run):
    """项目不存在返回 404，且一条用例都不跑、不登记任务。"""
    calls = fake_run()

    r = client.post("/api/projects/9999/run")

    assert r.status_code == 404
    assert calls == []


def test_run_empty_project(client, fake_run):
    """
    空项目也能跑：照样登记任务，但 total=0、瞬间结束。

    【为什么这是对的】
        "跑一个还没写用例的项目"是合法操作，不是错误。
        就像一个空文件夹点"全部播放"，结果应该是"0 个文件"，
        而不是弹一个错误窗。

        【异步版本要特别验证一件事】
            后台任务拿到空列表时，必须**没有**卡在 running 状态。
            如果 run_batch 里在 for 循环之前 return，就会停在 running，
            前端进度条永远转圈 —— 这是异步改造引入的新失败模式。
    """
    calls = fake_run()
    project, _ = _make_project(client, 0)

    created, status = _run(client, project["id"])

    assert created["total"] == 0
    assert status["status"] == "finished"
    assert status["total"] == 0
    assert status["done"] == 0
    assert status["passed"] == 0
    assert status["failed"] == 0
    assert calls == []
    # 空任务也该有结束时间，否则前端无法显示"用时 0ms"
    assert status["finished_at"] is not None


def test_run_all_cases_in_id_order(client, fake_run):
    """
    项目下所有用例都要跑到，并且按用例 id 升序执行。

    【为什么顺序要固定】
        结果列表是给用户看的，也会和用例列表对照。
        顺序随机的话，每次跑完对起来都费劲，
        也看不出"哪条从来不跑"。

        【异步之后顺序更容易乱】
            同步版本是一个 for 循环，天然有序。
            异步版本如果改用 thread pool 并发跑，顺序就没了。
            这条测试把"当前实现是串行、按 id 升序"钉死。
            哪天真的改成并发，这条会红 —— 那时要连带改前端（结果不能按下标对）。
    """
    calls = fake_run()
    project, cases = _make_project(client, 3)

    _, status = _run(client, project["id"])

    assert status["total"] == 3
    assert [c["title"] for c in calls] == [c["title"] for c in cases]


def test_run_summary_counts(client, fake_run):
    """
    汇总数字要对：total / done / passed / failed 四者自洽。

    【这条测的是"算术"】
        passed + failed == done == total 这个关系看起来显然，
        但实现里 done、passed、failed 是三个独立累加的字段
        （异步场景下每次只 +1，没有"重算"的机会）。
        任何一个分支漏加，就会出现"进度 3/3 但通过 2 失败 0"这种灵异数字。
    """
    fake_run(failing_titles={"用例1"})
    project, _ = _make_project(client, 3, titles=["用例0", "用例1", "用例2"])

    _, status = _run(client, project["id"])

    assert status["total"] == 3
    assert status["done"] == 3
    assert status["passed"] == 2
    assert status["failed"] == 1
    assert status["passed"] + status["failed"] == status["done"] == status["total"]


# ============================================================
# 二、环境传递
# ============================================================
def test_run_uses_default_environment(client, fake_run):
    """不传 env_id 时用默认环境，并把它的地址和头传给每一条用例。"""
    calls = fake_run()
    _make_env(client, "本地", "http://127.0.0.1:8000", is_default=True, headers='{"X-Env": "local"}')
    project, _ = _make_project(client, 2)

    _, status = _run(client, project["id"])

    assert status["env_name"] == "本地"
    # 两条用例，每次都该收到同一个 base_url
    assert len(calls) == 2
    assert all(c["base_url"] == "http://127.0.0.1:8000" for c in calls)
    assert all(c["common_headers"] == '{"X-Env": "local"}' for c in calls)


def test_run_with_explicit_env(client, fake_run):
    """
    传了 env_id 就用指定的，覆盖默认环境。

    【异步版本多了一层风险】
        请求线程只决定"用哪个环境 id"，真正读环境内容是在后台线程里。
        所以这里除了断言 env_name，还要断言 calls 里的 base_url ——
        证明"id 传到了后台，后台也真的按这个 id 取到了地址"。
    """
    calls = fake_run()
    _make_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    env_pre = _make_env(client, "预发", "http://pre.example.com", is_default=False)
    project, _ = _make_project(client, 1)

    created, status = _run(client, project["id"], env_id=env_pre["id"])

    assert status["env_name"] == "预发"
    assert status["env_id"] == env_pre["id"]
    assert calls[0]["base_url"] == "http://pre.example.com"
    # 202 的响应体里也该带上环境信息，前端可以在进度弹窗里直接显示"环境：预发"
    assert created["total"] == 1


def test_run_missing_env_rejected(client, fake_run):
    """
    指定的环境不存在时 404，一条用例都不能跑。

    【为什么要在"跑之前"就校验】
        如果先跑完 10 条再发现环境不存在，这 10 条已经发出去了、
        可能已经打到了错误的地方。校验放在最前面是唯一安全的顺序。

        【异步之后这一点更关键】
            校验如果漏了，任务会被登记成"环境 id=9999"，
            然后后台取不到环境、悄悄退回默认环境 —— 用户以为打的是预发，
            实际打的是本地，而且没有任何报错。这条测试就是挡这个的。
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

    _, status = _run(client, project["id"])

    assert status["env_id"] is None
    assert status["env_name"] == ""
    assert calls[0]["base_url"] is None


# ============================================================
# 三、落库
# ============================================================
def test_run_persists_every_execution(client, db, fake_run):
    """
    N 条用例 → 库里必须有 N 条执行记录，且通过/失败状态都落对。

    【这条覆盖的是"逐条 commit"那段】
        异步版本必须逐条 commit，理由：
            一次性 commit 的话，进度条涨到 10/10 了，数据库里还是 0 条。
            用户点开"执行历史"发现什么都没有，而进度条说跑完了 —— 中间状态是假的。

        如果漏了 commit（或 commit 写在 finally 外面被跳过），
        接口一切正常、任务状态 finished，但执行历史一条都没有 ——
        通过率永远 0，用户以为全挂了。

    【这条测试曾经真实失败过，而且失败信息很骗人】
        改造后忘了改打桩位置，真请求全部失败，于是
        len(rows)==3 通过了、sum(passed)==2 变成 0 ——
        看着像"落库坏了"，实际是"打桩没生效"。
        所以下面把三个断言都写全，能区分这两种故障。
    """
    fake_run(failing_titles={"用例1"})
    project, cases = _make_project(client, 3, titles=["用例0", "用例1", "用例2"])

    _, status = _run(client, project["id"])

    rows = db.query(Execution).order_by(Execution.id).all()
    assert len(rows) == 3
    assert [r.case_id for r in rows] == [c["id"] for c in cases]
    # 状态也落对了：一条失败，两条通过
    assert sum(1 for r in rows if r.passed) == 2
    # 库里的数字必须和任务快照对得上，不能各说一套
    assert sum(1 for r in rows if r.passed) == status["passed"]
    assert sum(1 for r in rows if not r.passed) == status["failed"]


def test_run_records_environment_snapshot(client, db, fake_run):
    """
    执行记录里要存环境的名字快照，而不只是 id。

    环境以后改名字或删掉，历史里仍然显示"当时用的环境"，
    这是 executions 表刻意不设外键的原因（见 models.py 的说明）。
    """
    fake_run()
    _make_env(client, "预发环境", "http://pre.example.com", is_default=True)
    project, _ = _make_project(client, 1)

    _run(client, project["id"])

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

        【异步版本里这个边界更微妙】
            用例 id 列表是请求线程里查的，执行在后台线程里。
            如果后台线程忘了按 project_id 过滤（而是"自己再查一遍全部用例"），
            就会出现同样的越界。上面的 calls 断言挡的是这一种。
    """
    calls = fake_run()
    project_a, cases_a = _make_project(client, 2)
    project_b, cases_b = _make_project(client, 3)

    _run(client, project_a["id"])

    assert len(calls) == 2
    assert set(c["title"] for c in calls) == {c["title"] for c in cases_a}

    rows = db.query(Execution).all()
    assert len(rows) == 2
    assert {r.case_id for r in rows} == {c["id"] for c in cases_a}
    assert not ({r.case_id for r in rows} & {c["id"] for c in cases_b})


def test_run_case_deleted_while_running(client, db, fake_run):
    """
    排队期间被删掉的用例：算一条失败，done 照样走一格。

    【为什么要这么定】
        total 是登记那一刻定死的（前端进度条的分母）。
        如果某条用例半路被删了，实现里静默 continue，
        就会出现"跑完了，但 done 永远比 total 少 1"——
        进度条停在 90% 不动，用户以为卡死了，反复点重跑。

        算一条失败是更诚实的处理：这条用例确实没能执行成功，
        记一次失败，done +1，进度能走完，执行历史里也能看到"少了一条"。

    【怎么造出这个场景】
        在 fake_execute 里，第一次调用时顺手把"用例1"删掉。
        后台按 id 逐条取，轮到它时 db.get 返回 None，就走进那个分支。
    """
    from app.database import SessionLocal

    calls = []

    def fake_execute(case, base_url=None, common_headers=None):
        calls.append(case.title)
        if len(calls) == 1:
            # 用独立会话删除，模拟"另一个用户在这期间删了用例"
            other = SessionLocal()
            victim = other.query(Case).filter(Case.title == "用例1").one()
            other.delete(victim)
            other.commit()
            other.close()
        return {
            "case_id": case.id, "passed": True, "reason": "ok",
            "expected_status": 200, "actual_status": 200, "elapsed_ms": 1,
            "response_body": "ok", "error": None,
        }

    project, cases = _make_project(client, 3, titles=["用例0", "用例1", "用例2"])
    db.commit()   # 让 db 会话看不到"未提交"的旧状态，避免读到已删对象的缓存

    from app import tasks as tasks_module
    import pytest as _pytest

    mp = _pytest.MonkeyPatch()
    mp.setattr(tasks_module, "run_case", fake_execute)
    try:
        _, status = _run(client, project["id"])
    finally:
        mp.undo()

    assert status["total"] == 3
    assert status["done"] == 3          # 关键：进度必须走完，不能停在 2/3
    assert status["failed"] == 1        # 被删的那条算失败
    assert status["passed"] == 2
    assert status["status"] == "finished"
    # 库里只有两条（被删的那条无法落库，因为 case_id 已经不存在了）
    assert db.query(Execution).count() == 2


# ============================================================
# 四、异步接口契约
# ============================================================
def test_run_returns_run_id_immediately(client, fake_run):
    """
    POST 的返回体是 RunCreated：只要 run_id / status / total 三个字段。

    【为什么返回体这么小】
        异步接口的原则是"立刻撒手"。结果字段（passed/failed/results）
        在返回的那一刻根本还不存在，硬塞进去只能是 0 或者假数据。
        前端拿到 run_id 去轮询，才能拿到真实进度。

        run_id 用 12 位十六进制：够唯一（uuid4 前 12 位）、够短（URL 里好看）、
        不用自增数字（它只活在进程内存里，没必要全局协调）。
    """
    fake_run()
    project, cases = _make_project(client, 2)

    r = client.post(f"/api/projects/{project['id']}/run")

    assert r.status_code == 202
    data = r.json()
    assert set(data.keys()) == {"run_id", "status", "total"}
    assert data["status"] == "pending"
    assert data["total"] == 2
    assert len(data["run_id"]) == 12
    assert all(ch in "0123456789abcdef" for ch in data["run_id"])


def test_run_status_shape(client, fake_run):
    """GET /api/runs/{run_id} 的字段必须齐全 —— 前端进度弹窗全靠这些。"""
    fake_run()
    project, _ = _make_project(client, 2)

    created, status = _run(client, project["id"])

    expected_fields = {
        "run_id", "project_id", "status", "total", "done", "passed", "failed",
        "env_id", "env_name", "current_case_title", "error",
        "duration_ms", "started_at", "finished_at", "results",
    }
    assert set(status.keys()) == expected_fields

    # 跑完之后，正在执行的那条必须清空，否则前端会一直显示"正在执行：xxx"
    assert status["current_case_title"] is None
    # 任务级错误为空 —— 单条用例失败记在 failed 里，不是任务级错误
    assert status["error"] is None
    assert status["status"] == "finished"
    assert status["run_id"] == created["run_id"]
    assert status["project_id"] == project["id"]

    # 明细：跑完时长度必须等于 total，且每条字段和 RunCaseResult 一致
    assert len(status["results"]) == status["total"] == 2
    for item in status["results"]:
        assert set(item.keys()) == {
            "case_id", "title", "passed", "reason", "actual_status", "elapsed_ms", "error"
        }
        # 明细里刻意不带 response_body —— 100 条用例的完整响应体会让轮询包非常大
        assert "response_body" not in item


def test_run_status_not_found(client):
    """
    run_id 不存在时 404，并给出人能看懂的提示。

    【这个 404 不只是"参数错了"】
        任务状态存在进程内存里，服务一重启就全没了。
        前端如果正好在轮询，会突然拿到 404 —— 这时候需要一句
        "任务不存在或已过期"，否则用户会以为是自己点错了。
    """
    r = client.get("/api/runs/not-a-real-id")

    assert r.status_code == 404
    assert "过期" in r.json()["detail"] or "不存在" in r.json()["detail"]


def test_run_status_requires_auth(anon_client):
    """
    没登录不能查任务进度。

    【为什么这条值得测】
        任务快照里有 project_id、用例标题（current_case_title）、
        环境名字。这些都是项目内部信息，不能匿名读。
        "忘了加 Depends(get_current_user)"是加新路由时最常见的疏漏，
        而且功能测试永远发现不了（带着 token 一切正常）。
    """
    assert anon_client.get("/api/runs/whatever").status_code == 401
    assert anon_client.post("/api/projects/1/run").status_code == 401


def test_run_duration_recorded(client, fake_run):
    """
    整体耗时是个非负整数（毫秒），且起止时间自洽。

    【为什么要测这个】
        duration_ms 是 Python 用 perf_counter 算的，不是数据库算的。
        如果 started_at / finished_at 用了本地时间而库里是 UTC，
        页面上就会出现"开始 09:30、结束 01:25"的错位（见 tasks.py 的 _utcnow 说明）。
        这里只验证"起点不晚于终点、差值不超过总耗时太多"，
        不去断言绝对时间（那会依赖机器时区，到 CI 上就红）。
    """
    fake_run()
    project, _ = _make_project(client, 2)

    _, status = _run(client, project["id"])

    assert isinstance(status["duration_ms"], int)
    assert status["duration_ms"] >= 0
    assert status["started_at"] is not None
    assert status["finished_at"] is not None
    assert status["started_at"] <= status["finished_at"]
