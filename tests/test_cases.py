"""
tests/test_cases.py —— 用例接口测试。

【和 test_projects.py 的关系】
    套路完全一样（准备 → 执行 → 断言），所以这里不再重复讲基础概念，
    重点放在用例接口独有的三个考点：

        1. 默认值：只传必填字段时，其余字段是不是按设计填好了
        2. 三条筛选：project_id / priority / keyword 单独和叠加是不是都对
        3. 归属保护：PATCH 不允许把用例挪到别的项目下

【本文件没有测执行接口 POST /api/cases/{id}/execute】
    因为它会真的发一次网络请求：慢、依赖外部服务、结果不稳定。
    这类"外部依赖"要用 monkeypatch 假造，属于第 4 步执行引擎测试的内容。
    混在这里测，会让整个测试套件时快时慢，很难排查。
"""

from sqlalchemy import func, select

from app.models import Execution


# ============================================================
# 准备数据的小工具
# ============================================================
def _create_project(client, name: str = "用例测试项目") -> int:
    """建个项目，返回 id（用例必须挂在某个项目下）。"""
    r = client.post("/api/projects", json={"name": name})
    assert r.status_code == 201, f"建项目失败：{r.status_code} {r.text}"
    return r.json()["id"]


def _create_case(client, project_id: int, **overrides) -> dict:
    """
    建条用例，返回响应体。

    只给最低要求（project_id / title / url）作为默认值，
    需要别的字段时用 overrides 传进来，比如：
        _create_case(client, pid, method="POST", priority="P0")
    """
    payload = {"project_id": project_id, "title": "默认标题", "url": "/ping"}
    payload.update(overrides)

    r = client.post("/api/cases", json=payload)
    assert r.status_code == 201, f"建用例失败：{r.status_code} {r.text}"
    return r.json()


# ============================================================
# 1. 新建：默认值
# ============================================================
def test_create_case_applies_defaults(client):
    """
    只传三个必填字段，其余都应该按 CaseCreate / Case 表的默认值填好。

    断言清单对应 schemas.py 里 CaseCreate 的每个默认值：
        method           → "GET"
        priority         → "P2"
        expected_status  → 200
        headers          → "{}"   （不是空字符串！这个和 body 的默认值不一样）
        body / description / expected_body → ""

    【为什么 headers 默认是 "{}" 而不是 ""】
        执行时 runner 会 json.loads(headers)。
        json.loads("{}") 得到空 dict，正常；
        json.loads("") 直接抛异常，虽然 runner 有兜底，
        但每次都走异常分支既慢又容易掩盖真问题。
        所以默认值就设计成 "{}"。这条断言守的是这个约定。
    """
    pid = _create_project(client)
    case = _create_case(client, pid)

    assert case["method"] == "GET"
    assert case["priority"] == "P2"
    assert case["expected_status"] == 200
    assert case["headers"] == "{}"
    assert case["description"] == ""
    assert case["body"] == ""
    assert case["expected_body"] == ""
    assert case["project_id"] == pid

    # created_at / updated_at 都来自数据库默认值，必须有值
    assert case["created_at"] is not None
    assert case["updated_at"] is not None


def test_create_case_with_all_fields(client):
    """所有字段都传时，应该原样保存（尤其是 headers 和 body 这种 JSON 字符串）。"""
    pid = _create_project(client)

    payload = dict(
        title="登录成功",
        description="输入正确账号密码，期望拿到 token",
        method="POST",
        url="{base_url}/login",
        headers='{"Content-Type": "application/json"}',
        body='{"username": "admin", "password": "123456"}',
        expected_status=200,
        expected_body="token",
        priority="P0",
    )
    case = _create_case(client, pid, **payload)

    for key, value in payload.items():
        assert case[key] == value, f"字段 {key} 没存对：期望 {value}，实际 {case[key]}"


def test_create_case_requires_existing_project(client):
    """
    project_id 指向不存在的项目时，必须返回 400，且提示是中文。

    【为什么是 400 而不是 404】
        404 表示"这个请求地址不存在"，
        而这里的地址 /api/cases 是存在的，问题出在请求体里的 project_id 不合法。
        "你给的数据有问题" → 400 Bad Request，语义才对。

    【为什么接口要自己查一次】
        数据库的外键也会拦，但抛出来的是 IntegrityError 一大串英文。
        接口先 db.get 查一遍，能返回"所属项目不存在"这种能直接展示给用户的提示。
    """
    r = client.post(
        "/api/cases",
        json={"project_id": 9999, "title": "孤儿用例", "url": "/ping"},
    )

    assert r.status_code == 400
    assert r.json()["detail"] == "所属项目不存在"


def test_create_case_requires_title(client):
    """
    title 是必填（Field(...)，三个点），不传应该被 Pydantic 拦在函数外，返回 422。

    【422 和 400 的区别，很值得分清】
        422 → 请求体结构不对（少了必填字段、类型错），FastAPI/Pydantic 在进函数前就拦了
        400 → 结构对，但业务上不合法（比如项目不存在）

        用户之前就在 /docs 上把 422 当成"创建失败"过 ——
        其实那只是文档里静态列出的"可能的错误响应"区块，不是真的报了错。
    """
    pid = _create_project(client)

    r = client.post("/api/cases", json={"project_id": pid, "url": "/ping"})

    assert r.status_code == 422


def test_headers_accepts_any_string(client):
    """
    接口层不校验 headers 的 JSON 格式 —— 坏 JSON 也能存进去。

    【这是设计取舍，不是 bug】
        headers 在数据库里是 Text，存什么都能存。
        校验放到接口层的话，用户存一条"半成品"用例就存不了了，
        体验反而差。真正需要 headers 的时刻是"执行"，由 runner 负责解析。

    【但要记住风险】
        runner 遇到坏 JSON 会静默降级成空头（不报错、不提示）。
        也就是说：用例看起来带了 Authorization，执行时其实什么都没带，
        排查起来非常费劲。
        所以第 4 步会用专门的 runner 测试把"降级行为"钉死，
        将来如果想改成"执行时报错"，改的时候测试会立刻告诉你影响面。
    """
    pid = _create_project(client)

    case = _create_case(client, pid, headers="{这不是合法json")

    assert case["headers"] == "{这不是合法json"


# ============================================================
# 2. 列表：三条筛选
# ============================================================
def test_list_cases_filter_by_project(client):
    """
    按 project_id 筛选，只能看到这个项目下的用例。

    这是前端"点左边项目、右边刷新用例列表"的核心接口，
    筛错了就会串项目 —— 属于必须钉死的行为。
    """
    pid_a = _create_project(client, "项目A")
    pid_b = _create_project(client, "项目B")

    _create_case(client, pid_a, title="A-1")
    _create_case(client, pid_a, title="A-2")
    _create_case(client, pid_b, title="B-1")

    r = client.get(f"/api/cases?project_id={pid_a}")

    assert r.status_code == 200
    data = r.json()["items"]
    assert len(data) == 2
    assert all(c["project_id"] == pid_a for c in data)


def test_list_cases_filter_by_priority_case_insensitive(client):
    """
    优先级筛选要不区分大小写：传 p0 和 P0 结果一样。

    实现里做了 priority.upper()，这条测试就是防止有人把它删掉。
    用户从 URL 里手敲参数时，大小写不统一的概率不低。
    """
    pid = _create_project(client)

    _create_case(client, pid, title="冒烟1", priority="P0")
    _create_case(client, pid, title="冒烟2", priority="P0")
    _create_case(client, pid, title="一般", priority="P2")

    r = client.get(f"/api/cases?priority=p0")

    assert r.status_code == 200
    data = r.json()["items"]
    assert len(data) == 2
    assert all(c["priority"] == "P0" for c in data)


def test_list_cases_filter_by_keyword(client):
    """
    关键词按标题做"包含"匹配（模糊搜索），不是精确匹配。

    搜"登录"应该同时命中"用户登录接口"和"登录失败"，
    但不能命中"订单创建"。这就是 ilike + %关键词% 的效果。
    """
    pid = _create_project(client)

    _create_case(client, pid, title="用户登录接口")
    _create_case(client, pid, title="登录失败-密码错误")
    _create_case(client, pid, title="订单创建")

    r = client.get("/api/cases?keyword=登录")

    assert r.status_code == 200
    titles = [c["title"] for c in r.json()["items"]]
    assert len(titles) == 2
    assert "订单创建" not in titles


def test_list_cases_combined_filters(client):
    """
    三个条件同时传时，必须是"交集"，不是"任意命中"。

    【为什么单独写一条】
        条件拼装很容易写成"满足任一条件就返回"。
        比如实现里如果误用 or_ 而不是连续 .where()，
        这条测试会立刻失败 —— 而单条件测试全都是通过的。
        多条件组合的 bug，只有组合测试能抓到。
    """
    pid_a = _create_project(client, "项目A")
    pid_b = _create_project(client, "项目B")

    _create_case(client, pid_a, title="登录成功", priority="P0")     # 唯一应该命中的
    _create_case(client, pid_a, title="登录失败", priority="P1")     # 优先级不匹配
    _create_case(client, pid_b, title="登录成功-副本", priority="P0") # 项目不匹配
    _create_case(client, pid_a, title="注册成功", priority="P0")     # 关键词不匹配

    r = client.get(f"/api/cases?project_id={pid_a}&priority=P0&keyword=登录")

    assert r.status_code == 200
    data = r.json()["items"]
    assert len(data) == 1
    assert data[0]["title"] == "登录成功"


def test_list_cases_newest_first(client):
    """
    列表按 id 倒序：最新建的排最前面。

    和项目列表相反（项目是 id 升序）。
    用例列表倒序是因为"刚加的用例应该一眼看到"，符合使用习惯。
    """
    pid = _create_project(client)
    _create_case(client, pid, title="第一条")
    _create_case(client, pid, title="第二条")
    _create_case(client, pid, title="第三条")

    titles = [c["title"] for c in client.get("/api/cases").json()["items"]]

    assert titles == ["第三条", "第二条", "第一条"]


# ============================================================
# 3. 详情
# ============================================================
def test_get_case_detail(client):
    """
    详情接口拿到的是"刚建的那一条"，且字段值原样返回。

    这条看着废话，但它顺带守住了两件容易坏的事：
        1. 路径 /api/cases/{id} 没被 /api/cases/{id}/execute 之类的兄弟路由抢走
        2. CaseOut 里至少 title 这个必填字段确实映射对了（改 schema 时最容易接错字段）
    """
    pid = _create_project(client)
    created = _create_case(client, pid, title="详情用例")

    r = client.get(f"/api/cases/{created['id']}")

    assert r.status_code == 200
    assert r.json()["title"] == "详情用例"


def test_get_case_not_found(client):
    """
    查不存在的用例要 404，且 detail 是一句人话。

    为什么要断言 detail 文案：
        前端"删除后点历史"这类场景会把 detail 直接弹给用户看。
        如果有人把它改成英文异常栈（比如直接把 SQLAlchemy 的 NoResultFound 抛出去），
        这条会立刻红。
    """
    r = client.get("/api/cases/9999")

    assert r.status_code == 404
    assert r.json()["detail"] == "用例不存在"


# ============================================================
# 4. 更新：部分更新 + 归属保护
# ============================================================
def test_patch_case_partial_update(client):
    """只改 title，description 和 priority 都不能动（PATCH 语义）。"""
    pid = _create_project(client)
    created = _create_case(client, pid, title="旧标题", description="旧描述", priority="P1")

    r = client.patch(f"/api/cases/{created['id']}", json={"title": "新标题"})

    assert r.status_code == 200
    data = r.json()
    assert data["title"] == "新标题"
    assert data["description"] == "旧描述"   # 没传的字段保持原样
    assert data["priority"] == "P1"


def test_patch_case_cannot_move_between_projects(client):
    """
    PATCH 传 project_id 也不能把用例挪到别的项目下。

    【为什么这条值得测】
        CaseUpdate 里刻意没有 project_id 字段。
        Pydantic v2 默认对"多出来的字段"是忽略，不是报错，
        所以传了也不会 422 —— 而是静默无效，返回 200。

        这就产生一个容易被误解的现象：
            调用方看到 200，以为挪成功了，其实什么都没发生。
        测试把这个行为明确写下来，将来如果有人想支持"挪项目"，
        改了实现后这条测试会失败，提醒他这是一次需要谨慎的语义变更
        （挪项目会牵动用例归属、执行历史归属等一串问题）。
    """
    pid_a = _create_project(client, "项目A")
    pid_b = _create_project(client, "项目B")

    created = _create_case(client, pid_a, title="不该挪走的用例")

    r = client.patch(
        f"/api/cases/{created['id']}",
        json={"project_id": pid_b, "title": "改标题可以"},
    )

    assert r.status_code == 200
    assert r.json()["project_id"] == pid_a, "用例被挪项目了，这是个严重问题"
    assert r.json()["title"] == "改标题可以"   # 允许的字段正常生效


def test_patch_case_not_found(client):
    """
    改一个不存在的用例要 404，不能 500，也不能"悄悄成功"。

    "悄悄成功"是指某些实现在 update 时先 setattr 再查，对象是 None 就会抛 AttributeError → 500；
    更阴的是先 commit 再判断，最后返回 200 但库里什么都没有。
    这条测试保证实现走的是"先取对象、没有就 404"这条路。
    """
    r = client.patch("/api/cases/9999", json={"title": "随便"})

    assert r.status_code == 404


# ============================================================
# 5. 删除：连带删执行历史
# ============================================================
def test_delete_case(client):
    """
    删除成功要 204 且**响应体为空**，删完再查是 404。

    【为什么连 r.text == "" 都要断言】
        204 No Content 的规范要求没有响应体。如果哪天有人给它加个
        `return {"ok": True}`，状态码还是 204，浏览器/axios 却可能拿到半截 body，
        前端 fetch 解析会报错。这条断言就是防这个。
    """
    pid = _create_project(client)
    created = _create_case(client, pid)

    r = client.delete(f"/api/cases/{created['id']}")

    assert r.status_code == 204
    assert r.text == ""
    assert client.get(f"/api/cases/{created['id']}").status_code == 404


def test_delete_case_cascades_executions(client, db):
    """
    删用例时，它的执行历史必须一起删掉。

    【为什么要用 db fixture 而不是走接口造数据】
        造执行记录的正常路径是调 POST /api/cases/{id}/execute，
        但那会真的发网络请求（第 4 步才处理）。
        这里只需要"库里有一条执行记录"这个前提，
        所以直接用 db fixture 往表里写一条，绕过接口。

    这体现了测试的一个基本原则：
        造数据的手段可以随便选（接口 / 直接写库 / 工厂函数），
        但被验证的动作必须走真实路径 —— 这里被验证的是 DELETE 接口。
    """
    pid = _create_project(client)
    created = _create_case(client, pid)

    # 直接往 executions 表塞一条记录
    db.add(Execution(case_id=created["id"], passed=False, reason="手工造的测试记录"))
    db.commit()

    assert client.delete(f"/api/cases/{created['id']}").status_code == 204

    # 用 SQL count 查库里真实剩下的条数（不受 session 缓存影响）
    remaining = db.scalar(
        select(func.count()).select_from(Execution).where(Execution.case_id == created["id"])
    )
    assert remaining == 0, f"删用例后仍残留 {remaining} 条执行记录"
