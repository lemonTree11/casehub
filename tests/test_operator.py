"""
tests/test_operator.py —— "谁跑的"这件事：executions 表的 user_id / username

【为什么单独一个文件】
    这两列不是某个接口独有的，而是**所有执行入口都要写对**的一件横切事实：
        单条执行   POST /api/cases/{id}/execute
        批量执行   POST /api/projects/{id}/run  →  后台线程写库
    两边是两段独立的代码（一个在路由里直接写，一个在 app/tasks.py 里写），
    最容易出现"改了一边忘了另一边"。放一起测，漏一边立刻红。

【这一组测试真正防的是什么】
    1. 批量执行里忘了把 user 传给后台 → 后台线程没有请求上下文，只能填 NULL，
       功能看着完全正常，只是历史里"谁跑的"永远空着。手工点页面发现不了。
    2. 有人图省事把 username 写成 hardcode "admin" → 加第二个用户后立刻暴露。
    3. 老数据（迁移前）user_id 是 NULL → 接口不能因此 500，要能正常返回。
    4. 改名后历史跟着变 → 说明存的是 join 出来的当前值，不是快照。这会
       "篡改历史"：三个月前明明是张三跑的，现在显示成张三的新名字。
"""

from app.database import SessionLocal
from app.models import Execution, User
from app.security import hash_password


def _make_user(username: str, password: str = "pass1234") -> int:
    """
    直接往库里插一个用户，返回 id。

    不走接口是因为现在**没有**注册 / 建用户的接口（用户管理页还在计划里）。
    这也顺带说明了"加第二个用户"目前只能靠改库 —— 那是下一阶段的事。
    """
    db = SessionLocal()
    try:
        user = User(username=username, password_hash=hash_password(password))
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def _make_project_with_case(client, n: int = 1) -> tuple[dict, list[dict]]:
    """建一个项目 + n 条用例，返回（项目, 用例列表）。批量执行类测试的标准前提。"""
    project = client.post("/api/projects", json={"name": f"操作人项目-{n}"}).json()
    cases = []
    for i in range(n):
        r = client.post(
            "/api/cases",
            json={"project_id": project["id"], "title": f"操作人用例{i}", "url": "/api/health"},
        )
        assert r.status_code == 201, r.text
        cases.append(r.json())
    return project, cases


# ============================================================
# 一、单条执行
# ============================================================
def test_single_execute_records_operator(client, monkeypatch):
    """
    单条执行后，返回体和库里都要有操作人。

    【为什么返回体里也要有】
        前端点完"执行"，可以直接把这条记录塞进表格，不需要再查一次历史。
        如果返回体不带 username，前端就只能猜"应该是我吧"。
    """
    from app.routers import cases as cases_router

    monkeypatch.setattr(
        cases_router,
        "run_case",
        lambda case, base_url=None, common_headers=None: {
            "case_id": case.id, "passed": True, "reason": "ok",
            "expected_status": 200, "actual_status": 200, "elapsed_ms": 3,
            "response_body": "ok", "error": None,
        },
    )
    _, cases = _make_project_with_case(client, 1)

    r = client.post(f"/api/cases/{cases[0]['id']}/execute")

    assert r.status_code == 200
    data = r.json()
    # 测试里 client 用的是默认 admin 登录的
    assert data["username"] == "admin"
    assert data["user_id"] == 1


def test_single_execute_uses_real_user_not_hardcoded_admin(anon_client, monkeypatch):
    """
    换个用户跑，记录的必须是**这个人**，不是 admin。

    【这条才是真正的守卫】
        如果代码里图省事写了 username="admin"，上面那条测试照样是绿的
        （因为测试默认就用 admin 登录）。造一个 alice 用她的 token 跑一次，
        才能证明写进去的是"当前登录用户"。

    【为什么用 anon_client】
        它是不带 token 的裸 client，正好适合"自己带 alice 的 token"这个场景，
        不用去改共享 client 的默认头（那样会污染后面的断言）。
    """
    from app.routers import cases as cases_router

    monkeypatch.setattr(
        cases_router,
        "run_case",
        lambda case, base_url=None, common_headers=None: {
            "case_id": case.id, "passed": True, "reason": "ok",
            "expected_status": 200, "actual_status": 200, "elapsed_ms": 3,
            "response_body": "ok", "error": None,
        },
    )
    alice_id = _make_user("alice")

    r = anon_client.post(
        "/api/auth/login", json={"username": "alice", "password": "pass1234"}
    )
    assert r.status_code == 200, r.text
    alice_token = r.json()["access_token"]

    # 建项目/用例要用一个能写的身份 —— 用 alice 自己
    headers = {"Authorization": f"Bearer {alice_token}"}
    project = anon_client.post("/api/projects", json={"name": "alice 的项目"}, headers=headers).json()
    case = anon_client.post(
        "/api/cases",
        json={"project_id": project["id"], "title": "alice 的用例", "url": "/api/health"},
        headers=headers,
    ).json()

    r = anon_client.post(f"/api/cases/{case['id']}/execute", headers=headers)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["username"] == "alice"
    assert data["user_id"] == alice_id
    assert data["user_id"] != 1     # 明确排除"永远是 admin"


# ============================================================
# 二、批量执行（后台线程）
# ============================================================
def test_batch_run_records_operator(client, db, monkeypatch):
    """
    批量执行由**后台线程**写库，操作人也必须记上。

    【这是本次最容易漏的一条】
        后台线程没有请求上下文，拿不到 Depends 注入的 User。
        所以必须在请求线程里把 user_id/username 塞进任务对象，
        后台写 Execution 时再从任务上取。
        漏了的话一切功能正常，只有历史里"谁跑的"是空的。
    """
    from app import tasks

    monkeypatch.setattr(
        tasks,
        "run_case",
        lambda case, base_url=None, common_headers=None: {
            "case_id": case.id, "passed": True, "reason": "ok",
            "expected_status": 200, "actual_status": 200, "elapsed_ms": 3,
            "response_body": "ok", "error": None,
        },
    )
    project, cases = _make_project_with_case(client, 3)

    r = client.post(f"/api/projects/{project['id']}/run")
    assert r.status_code == 202, r.text

    rows = db.query(Execution).all()
    assert len(rows) == 3
    assert {row.user_id for row in rows} == {1}
    assert {row.username for row in rows} == {"admin"}


# ============================================================
# 三、历史接口
# ============================================================
def test_execution_history_exposes_operator(client, monkeypatch):
    """
    执行历史接口要带操作人 —— 这是用户唯一能看到"谁跑的"的出口。
    """
    from app.routers import cases as cases_router

    monkeypatch.setattr(
        cases_router,
        "run_case",
        lambda case, base_url=None, common_headers=None: {
            "case_id": case.id, "passed": False, "reason": "状态码不符",
            "expected_status": 200, "actual_status": 500, "elapsed_ms": 8,
            "response_body": "err", "error": None,
        },
    )
    _, cases = _make_project_with_case(client, 1)
    client.post(f"/api/cases/{cases[0]['id']}/execute")

    r = client.get(f"/api/cases/{cases[0]['id']}/executions")

    assert r.status_code == 200
    item = r.json()[0]
    assert item["username"] == "admin"
    assert item["user_id"] == 1


def test_legacy_execution_without_operator(client, db):
    """
    迁移前的老记录 user_id 是 NULL、username 是空串，接口必须能正常返回。

    【为什么专门测这个】
        加 NOT NULL 列时最经典的翻车是"老数据塞不进去"，
        但更隐蔽的是"塞进去了，读的时候炸"。这里直接造一条老记录验证读路径：
        接口要返回 200，user_id=None、username=""，前端显示"—"。

    【2026-12 换 MySQL 时这里红过一次，值得记一下】
        最早这条测试故意用 case_id=0（不存在的用例）来造老数据，理由是
        "历史查询不 join cases，随便给个 id 也能读出来"。在 SQLite 上能过，
        因为 SQLite **默认不检查外键**；换到 MySQL 立刻报 1452：
        Cannot add or update a child row: a foreign key constraint fails。
        也就是说：这条测试原本在验证一个"数据库根本不允许存在的数据"。
        现在改成先建真实用例、再用真实 case_id 造老记录 —— 测的还是
        "user_id 为 NULL 时能不能读"，不再顺手依赖"SQLite 不查外键"这个特性。
        （顺带一个知识点：SQLite 要开 `PRAGMA foreign_keys=ON` 才管外键，
          默认是关的，所以同一个 bug 在 SQLite 上永远看不出来。）
    """
    project, cases = _make_project_with_case(client, 1)
    db.add(
        Execution(
            case_id=cases[0]["id"],
            passed=True,
            reason="迁移前的老记录",
            expected_status=200,
            actual_status=200,
            elapsed_ms=5,
            response_body="ok",
            user_id=None,
            username="",
        )
    )
    db.commit()

    r = client.get(f"/api/cases/{cases[0]['id']}/executions")

    assert r.status_code == 200
    item = r.json()[0]
    assert item["user_id"] is None
    assert item["username"] == ""


def test_operator_is_a_snapshot_not_a_live_join(client, db, monkeypatch):
    """
    改了用户名之后，历史记录里仍然是**当时的名字**。

    【这是一个设计决定，不是 bug】
        executions 存 username 副本而不设外键、不做 join，理由和 env_name 完全一样：
        历史记录应该反映"当时发生了什么"。张三改名成 zhangsan 之后，
        三个月前那条记录仍然该显示"张三"——否则就是在篡改历史。

        如果哪天有人把 username 改成实时 join users 表，这条测试会红。
    """
    from app.routers import cases as cases_router

    monkeypatch.setattr(
        cases_router,
        "run_case",
        lambda case, base_url=None, common_headers=None: {
            "case_id": case.id, "passed": True, "reason": "ok",
            "expected_status": 200, "actual_status": 200, "elapsed_ms": 3,
            "response_body": "ok", "error": None,
        },
    )
    _, cases = _make_project_with_case(client, 1)
    client.post(f"/api/cases/{cases[0]['id']}/execute")

    # 改掉 admin 的名字
    admin = db.query(User).filter(User.username == "admin").one()
    admin.username = "改名后的管理员"
    db.commit()

    r = client.get(f"/api/cases/{cases[0]['id']}/executions")
    assert r.json()[0]["username"] == "admin"   # 快照，不跟着变

    # 而"当前用户"接口拿到的是新名字 —— 两处各自反映自己的时间点
    me = client.get("/api/auth/me")
    assert me.json()["username"] == "改名后的管理员"
