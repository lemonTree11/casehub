"""
tests/test_environments.py —— 环境接口测试，重点验"全局只能有一个默认环境"。

【环境这个概念为什么存在】
    用例里通常只写路径（/login），域名交给环境提供。
    这样同一批用例切环境就能在测试 / 预发 / 生产之间跑，不用逐条改 URL。

【本文件的核心：唯一默认环境】
    is_default=True 的那个环境，在"执行用例不传 env_id"时会被自动选中。
    如果同时存在两个默认，那到底选哪个？结果不确定 —— 属于必须杜绝的状态。

    数据库层面没有"唯一布尔"这种约束（技术上能做，但很麻烦），
    所以是靠代码保证的：environments.py 里的 _clear_other_defaults。
    谁把自己设成默认，别人就全部取消。

    这个规则有个特点：**错误不会立刻暴露**。
    多出一个默认环境时，接口照样返回 200，页面也不报错，
    只是某天执行用例时突然发现"怎么打到生产环境去了"。
    这种"静默错误"正是测试必须覆盖的。
"""

from app.models import Case, Environment, Execution, Project


# ============================================================
# 小工具
# ============================================================
def _create_env(client, name: str, base_url: str = "http://127.0.0.1:8000", **overrides) -> dict:
    """建一个环境，返回响应体。"""
    payload = {"name": name, "base_url": base_url}
    payload.update(overrides)
    r = client.post("/api/environments", json=payload)
    assert r.status_code == 201, f"建环境失败：{r.status_code} {r.text}"
    return r.json()


def _default_names(client) -> list[str]:
    """
    从列表接口里挑出当前所有"默认环境"的名字。

    用接口查而不是查数据库，是刻意的：
        要验证的是"用户看到的默认状态"，而不只是表里的字段。
        万一某天加了缓存层，表对了但接口返回旧的，这条也会红。
    """
    return [
        e["name"]
        for e in client.get("/api/environments").json()["items"]
        if e["is_default"]
    ]


# ============================================================
# 1. 新建
# ============================================================
def test_create_environment(client):
    """建环境的基本流程：状态码 201，字段原样保存。"""
    r = client.post(
        "/api/environments",
        json={
            "name": "测试环境",
            "base_url": "http://test.example.com",
            "headers": '{"X-From": "test"}',
        },
    )

    assert r.status_code == 201
    data = r.json()
    assert data["id"] > 0
    assert data["name"] == "测试环境"
    assert data["base_url"] == "http://test.example.com"
    assert data["headers"] == '{"X-From": "test"}'
    # 没传 is_default，默认是 False —— 新建环境不应该自动变成默认
    assert data["is_default"] is False
    assert data["created_at"] is not None


def test_create_environment_default_headers(client):
    """不传 headers 时默认是 "{}"，不是空字符串。

    【为什么要关心这个默认值】
        执行时 runner 会 json.loads(环境 headers)。
        json.loads("{}") 正常返回空 dict；
        json.loads("") 抛异常，虽然 runner 有兜底，但会走异常分支。
        默认值选 "{}" 就是为了一开始就不踩这个坑。
    """
    env = _create_env(client, "无头环境")

    assert env["headers"] == "{}"


def test_create_duplicate_name(client):
    """环境名重复返回 409，和项目重名的处理保持一致。"""
    _create_env(client, "重名环境")

    r = client.post(
        "/api/environments", json={"name": "重名环境", "base_url": "http://other.com"}
    )

    assert r.status_code == 409
    assert "已存在" in r.json()["detail"]


def test_create_requires_base_url(client):
    """base_url 是必填（Field(...)），不传由 Pydantic 拦在函数外，返回 422。"""
    r = client.post("/api/environments", json={"name": "缺地址"})

    assert r.status_code == 422


# ============================================================
# 2. 唯一默认环境 —— 新建时的规则
# ============================================================
def test_create_default_clears_previous_default(client):
    """
    把新环境设为默认时，原来的默认必须自动取消。

    【这是本文件最重要的一条】
        验证 _clear_other_defaults 真的在 create 分支里生效了。
        如果这段逻辑被删掉，两个环境都是默认，
        执行用例时不传 env_id 会取到哪一个取决于 SQL 的返回顺序 ——
        今天是本地、明天可能是生产，是典型的生产事故源头。
    """
    env_a = _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    assert env_a["is_default"] is True
    assert _default_names(client) == ["本地"]

    env_b = _create_env(client, "预发", "http://pre.example.com", is_default=True)

    # 新的成了默认，且自己确实是 True
    assert env_b["is_default"] is True

    # 关键：全局只剩一个默认
    assert _default_names(client) == ["预发"]


def test_create_non_default_keeps_existing_default(client):
    """
    新建一个"非默认"环境，不应该影响现有的默认环境。

    【为什么单独测这条】
        _clear_other_defaults 只在 is_default 为真时才调用。
        如果有人把调用条件写错（比如无条件调用），
        那每建一个环境，默认环境就没了 —— 用户会莫名其妙地"默认丢失"。
    """
    _create_env(client, "本地", is_default=True)

    _create_env(client, "预发", "http://pre.example.com", is_default=False)

    assert _default_names(client) == ["本地"]


def test_create_environment_can_be_default_and_listed_first(client):
    """默认环境不一定排在列表第一个，列表只按 id 升序，跟默认与否无关。"""
    _create_env(client, "先建的", "http://a.com", is_default=False)
    _create_env(client, "后建的", "http://b.com", is_default=True)

    names = [e["name"] for e in client.get("/api/environments").json()["items"]]

    assert names == ["先建的", "后建的"]


# ============================================================
# 3. 列表 / 详情
# ============================================================
def test_list_environments_empty(client):
    """没有环境时 items 为空，前端可以显示空态。"""
    r = client.get("/api/environments")

    assert r.status_code == 200
    data = r.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["pages"] == 0


def test_list_environments_ordered_by_id(client):
    """列表按 id 升序，顺序稳定。"""
    _create_env(client, "A", "http://a.com")
    _create_env(client, "B", "http://b.com")

    data = client.get("/api/environments").json()["items"]

    assert [e["name"] for e in data] == ["A", "B"]
    assert data[0]["id"] < data[1]["id"]


def test_get_environment_detail(client):
    """
    环境详情返回刚建的那条。

    环境是"执行时的上下文"，前端编辑环境时会先拉一次详情填表单，
    所以这条同时守住"列表字段和详情字段一致"（同一个 EnvironmentOut）。
    """
    env = _create_env(client, "详情环境")

    r = client.get(f"/api/environments/{env['id']}")

    assert r.status_code == 200
    assert r.json()["name"] == "详情环境"


def test_get_environment_not_found(client):
    """
    查不存在的环境：404 + 中文 detail（前端会直接把这句话弹出来）。
    """
    r = client.get("/api/environments/9999")

    assert r.status_code == 404
    assert r.json()["detail"] == "环境不存在"


# ============================================================
# 4. 更新
# ============================================================
def test_patch_environment_partial(client):
    """只改 base_url，name 和 headers 不能动。"""
    env = _create_env(client, "原环境", "http://old.com", headers='{"A": "1"}')

    r = client.patch(f"/api/environments/{env['id']}", json={"base_url": "http://new.com"})

    assert r.status_code == 200
    data = r.json()
    assert data["base_url"] == "http://new.com"
    assert data["name"] == "原环境"
    assert data["headers"] == '{"A": "1"}'


def test_patch_set_default_clears_others(client):
    """
    把一个已有环境 PATCH 成默认时，原来的默认也要被取消。

    【和"新建时设默认"是两条不同的代码路径】
        create 分支在第 67 行，update 分支在第 101 行。
        两处都调了 _clear_other_defaults，但触发条件写法不同。
        只测其中一处，另一处写错了照样发现不了。
    """
    _create_env(client, "本地", "http://127.0.0.1:8000", is_default=True)
    env_b = _create_env(client, "预发", "http://pre.example.com", is_default=False)

    r = client.patch(f"/api/environments/{env_b['id']}", json={"is_default": True})

    assert r.status_code == 200
    assert r.json()["is_default"] is True
    assert _default_names(client) == ["预发"]


def test_patch_default_to_false_leaves_no_default(client):
    """
    把唯一的默认环境取消默认后，全局就没有默认环境了 —— 这是允许的状态。

    【为什么允许"没有默认"】
        强制必须有一个默认，会让"删掉默认环境"这种操作变得别扭
        （删了还得自动挑一个顶上，凭什么挑它？）。
        没有默认时，执行相对路径的用例会如实报"缺少环境"，
        用户自己一看就懂了，比系统瞎猜更好。
    """
    env = _create_env(client, "本地", is_default=True)

    r = client.patch(f"/api/environments/{env['id']}", json={"is_default": False})

    assert r.status_code == 200
    assert _default_names(client) == []


def test_patch_default_true_when_already_default(client):
    """
    已经是默认的环境，再 PATCH 一次 is_default=True 也应该正常（幂等）。

    【为什么提这个】
        实现里用的是 data.get("is_default") 判断"这次有没有传"，
        而不是 env.is_default 判断"当前是不是"。
        两种写法在大多数情况下结果一样，
        但用 env.is_default 的话，重复设默认会多触发一次全表更新。
        这条测试保证重复操作不会出岔子（比如把自己也清掉）。
    """
    env = _create_env(client, "本地", is_default=True)

    r = client.patch(f"/api/environments/{env['id']}", json={"is_default": True})

    assert r.status_code == 200
    assert r.json()["is_default"] is True
    assert _default_names(client) == ["本地"]


def test_patch_not_found(client):
    """
    改不存在的环境：404，不是 500（实现必须先取对象再赋值）。
    """
    r = client.patch("/api/environments/9999", json={"name": "随便"})

    assert r.status_code == 404


# ============================================================
# 5. 删除
# ============================================================
def test_delete_environment(client):
    """删除返回 204，删完查不到。"""
    env = _create_env(client, "待删环境")

    r = client.delete(f"/api/environments/{env['id']}")

    assert r.status_code == 204
    assert r.text == ""
    assert client.get(f"/api/environments/{env['id']}").status_code == 404


def test_delete_not_found(client):
    """
    删不存在的环境：404。

    和"删已存在的环境"是两条不同的代码路径（一个有对象、一个没有），
    少测一条就等于有一半的分支没被走过。
    """
    r = client.delete("/api/environments/9999")

    assert r.status_code == 404


def test_delete_environment_keeps_execution_history(client, db):
    """
    删掉环境后，历史执行记录里的"环境名"仍然保留 —— 这是刻意设计。

    【背后的设计取舍，值得理解】
        executions 表里存的是 env_id + env_name 的**副本**，而不是外键。
        如果做成外键 + 级联删除：
            删掉"预发环境"，历史上所有"在预发环境跑过"的记录会被一起删掉。
            这等于篡改历史 —— 用户只是不想再用这个环境了，
            并不想抹掉"上周在预发跑挂过 3 次"这件事。

        存副本的代价是：环境改名后，老记录里还是旧名字。
        但这个"代价"恰恰是对的 —— 历史记录就该反映"当时"的情况。

        这条测试同时钉住了两件事：
            1. 删环境不会被外键拦住（不报错）
            2. 历史记录还在，且 env_name 还是当时的名字
    """
    # 用 db 直接造数据：项目 → 用例 → 环境 → 一条执行记录
    # （不走执行接口，因为那会真的发网络请求）
    project = Project(name="历史测试项目")
    db.add(project)
    db.flush()

    case = Case(project_id=project.id, title="历史用例", url="/ping")
    db.add(case)
    db.flush()

    env = Environment(name="将被删除的环境", base_url="http://old.example.com")
    db.add(env)
    db.flush()

    db.add(
        Execution(
            case_id=case.id,
            env_id=env.id,
            env_name=env.name,
            passed=True,
            reason="全部断言通过",
            expected_status=200,
            actual_status=200,
            elapsed_ms=10,
        )
    )
    db.commit()

    env_id = env.id

    # 通过接口删掉环境
    assert client.delete(f"/api/environments/{env_id}").status_code == 204

    # 历史记录还在，环境名还是当时的名字
    history = client.get(f"/api/cases/{case.id}/executions").json()
    assert len(history) == 1
    assert history[0]["env_name"] == "将被删除的环境"
    assert history[0]["env_id"] == env_id