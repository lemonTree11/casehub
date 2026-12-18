"""
tests/test_projects.py —— 项目接口的增删改查测试。

【这一步在测什么】
    /api/projects 下的 5 个接口：
        GET    /api/projects          列表
        POST   /api/projects          新建（含重名拦截）
        GET    /api/projects/{id}     详情（含不存在时的 404）
        PATCH  /api/projects/{id}     部分更新
        DELETE /api/projects/{id}     删除（含级联删用例）

【为什么先测项目、后测用例】
    项目是"父"，用例是"子"。父的增删改查跑通了，
    后面测用例时才能放心地用"建个项目"当准备工作。

【测试的写法有个固定套路：准备 → 执行 → 断言】
    准备：造数据（比如先建一个项目）
    执行：调接口
    断言：检查状态码 + 响应内容 + 副作用（比如数据库里真的少了）
    三条缺一不可。只断言状态码 201 不够 —— 万一返回的是个空壳呢？
"""


# ============================================================
# 一个小工具函数
# ============================================================
# 注意：它不是 fixture，也没有 test_ 前缀，pytest 不会把它当成测试去跑，
# 只是给下面几个测试共用的"建项目"动作，避免每处都写一遍 post 和 json。
def _create_project(client, name: str, description: str = "") -> dict:
    """建一个项目，断言必须成功，返回响应体（一个 dict）。"""
    r = client.post("/api/projects", json={"name": name, "description": description})
    # 把失败信息带进断言消息里，测试挂了能直接看到原因，不用再去翻日志
    assert r.status_code == 201, f"建项目应当成功，实际 {r.status_code}：{r.text}"
    return r.json()


# ============================================================
# 1. 新建
# ============================================================
def test_create_project(client):
    """
    正常的建项目流程。

    要断言的四个点：
        1. 状态码 201（创建成功是 201，不是 200）
        2. id 有值 —— 证明真的插进库了、自增主键生效了
        3. name / description 原样存下来了
        4. created_at 不为空 —— 这条最容易被忽略

    【为什么单拎出 created_at？】
        它是数据库的 server_default 生成的。
        如果接口里只写了 add + commit、忘了 refresh，
        返回的对象上 created_at 还是 None，响应就会缺这个字段。
        这条断言正好能把这个坑测出来。
    """
    r = client.post(
        "/api/projects",
        json={"name": "用户中心", "description": "用户注册、登录、资料相关接口"},
    )

    assert r.status_code == 201
    data = r.json()

    assert data["id"] > 0
    assert data["name"] == "用户中心"
    assert data["description"] == "用户注册、登录、资料相关接口"
    assert data["created_at"] is not None


def test_create_project_without_description(client):
    """
    不传 description 也应该成功。

    ProjectCreate 里 description 的默认值是 ""，
    这条测试就是在验证"默认值真的起了作用"，而不是漏传就报 422。
    """
    r = client.post("/api/projects", json={"name": "订单服务"})

    assert r.status_code == 201
    assert r.json()["description"] == ""


def test_create_duplicate_name_rejected(client):
    """
    重名必须被拦，返回 409 Conflict。

    【为什么不是 500 也不是 422？】
        422 是"参数格式不对"（比如 name 传了数字），
        409 才是"请求本身合法，但和现有数据冲突"。
        REST 里重名、重复提交这类都归 409。

    【为什么这条重要】
        数据库层面 name 有 unique 约束，就算接口不查重，插入时也会报错。
        但那个报错是一大串 IntegrityError 英文，前端没法展示给用户。
        接口层主动查一次、返回中文提示，体验完全不同。
        这条测试同时守住了"能拦住"和"状态码对"两件事。
    """
    _create_project(client, "重复测试项目")

    r = client.post("/api/projects", json={"name": "重复测试项目"})

    assert r.status_code == 409
    # detail 里有中文提示，前端可以直接弹出来
    assert "已存在" in r.json()["detail"]


# ============================================================
# 2. 列表
# ============================================================
def test_list_projects(client):
    """
    列表要能返回刚建的所有项目，并且按 id 升序。

    【为什么顺序也要断言？】
        前端侧栏的项目列表是按顺序渲染的。
        如果某天有人改了 order_by，列表顺序乱了，用户会觉得"项目跳来跳去"。
        接口的返回顺序也是一种契约，值得钉住。
    """
    _create_project(client, "项目A")
    _create_project(client, "项目B")

    r = client.get("/api/projects")

    assert r.status_code == 200
    data = r.json()

    # 【注意】列表接口改成分页结构后，数据在 data["items"] 里，
    # 外面还包着 total / page / page_size / pages 四个字段。
    # 这正是"接口是契约"的代价：改结构，所有调用方都要跟着改。
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert [p["name"] for p in data["items"]] == ["项目A", "项目B"]
    # 断言 id 严格递增，坐实"按 id 升序"
    assert data["items"][0]["id"] < data["items"][1]["id"]


def test_list_projects_empty(client):
    """
    一条数据都没有时，items 应该是空列表，而不是 404 或 null。

    【这条的价值】
        空列表和"接口挂了"在界面上表现完全不同：
        空列表前端可以显示"还没有项目，点这里新建"，
        404 就只能报错了。空态也是一种合法状态。

    【pages 为什么是 0 而不是 1】
        没数据时"共 0 页"才是老实说法。
        如果返回 1 页，前端会渲染出"第 1 页 / 共 1 页"，
        但点进去是空的，看起来像 bug。
    """
    r = client.get("/api/projects")

    assert r.status_code == 200
    data = r.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["pages"] == 0


# ============================================================
# 3. 详情
# ============================================================
def test_get_project_detail(client):
    """按 id 查详情，字段应当和创建时一致。"""
    created = _create_project(client, "支付服务", "支付相关")

    r = client.get(f"/api/projects/{created['id']}")

    assert r.status_code == 200
    data = r.json()
    assert data["id"] == created["id"]
    assert data["name"] == "支付服务"


def test_get_project_not_found(client):
    """
    查一个不存在的 id，必须返回 404，而不是 500 或者空对象。

    【这类"异常路径"测试的价值常被低估】
        正常路径写得再漂亮，用户手抖点到一个已删除的项目时，
        返回 500 就会让前端白屏。
        404 是明确告诉前端"这东西没了，你可以刷新列表了"。
    """
    r = client.get("/api/projects/9999")

    assert r.status_code == 404
    assert r.json()["detail"] == "项目不存在"


# ============================================================
# 4. 更新（PATCH 的核心考点）
# ============================================================
def test_patch_only_updates_given_fields(client):
    """
    只传 description 时，name 必须保持原样 —— 这是 PATCH 和 PUT 的分水岭。

    【这条是本文件最值得看的一条】
        接口里用的是 model_dump(exclude_unset=True)。
        如果哪天有人把它改成 model_dump()（去掉 exclude_unset），
        没传的 name 会变成 None，然后被 setattr 到对象上，
        轻则 name 变成 "None"，重则直接违反非空约束报错。

        而这个 bug 在手工点页面时几乎测不出来 ——
        因为前端表单通常会把所有字段都填上再提交，看起来一切正常。
        只有自动化测试能稳定地测出来。
    """
    created = _create_project(client, "原名字", "原描述")
    pid = created["id"]

    r = client.patch(f"/api/projects/{pid}", json={"description": "改过的描述"})

    assert r.status_code == 200
    data = r.json()

    assert data["description"] == "改过的描述"
    # 关键断言：name 没动
    assert data["name"] == "原名字"


def test_patch_name(client):
    """改名字也应该生效，并且新名字能被列表读到（说明真的写进库了）。"""
    created = _create_project(client, "改名前")
    pid = created["id"]

    r = client.patch(f"/api/projects/{pid}", json={"name": "改名后"})
    assert r.status_code == 200
    assert r.json()["name"] == "改名后"

    # 再从列表读一次：证明改动落到了数据库，而不是只改了内存里的对象
    listed = client.get("/api/projects").json()["items"]
    assert [p["name"] for p in listed] == ["改名后"]


def test_patch_empty_body_keeps_everything(client):
    """
    PATCH 一个空对象 {}，什么都不该变。

    这是 exclude_unset 的极限情况：一个字段都没传，循环一次都不会进，
    commit 之后对象还是原样。如果这里意外清空了数据，说明实现有问题。
    """
    created = _create_project(client, "不动项目", "不动描述")

    r = client.patch(f"/api/projects/{created['id']}", json={})

    assert r.status_code == 200
    assert r.json()["name"] == "不动项目"
    assert r.json()["description"] == "不动描述"


def test_patch_missing_project(client):
    """更新一个不存在的项目，返回 404。"""
    r = client.patch("/api/projects/9999", json={"name": "随便"})

    assert r.status_code == 404


def test_patch_name_to_existing_name_is_409(client):
    """
    把项目 B 改成项目 A 已经叫的名字：409，不是 500。

    【这条是 2026-12 补的，补之前是个真 bug】
        新建项目会查重给 409，但 PATCH 没查。改成重名时数据库唯一约束抛
        IntegrityError，一路冒到 FastAPI 就是 500 "Internal Server Error"。
        用户看到 500 只会以为"服务挂了"，根本想不到是自己名字撞了。

    顺便守第二个坑：**改描述不改名时不能误报 409**。
        查重语句如果写成 `where(name == 新名字)` 而忘了 `id != 自己`，
        那么"名字没变"也会被自己撞到，所有改名之外的 PATCH 全挂。
    """
    _create_project(client, "项目甲")
    b = _create_project(client, "项目乙")

    r = client.patch(f"/api/projects/{b['id']}", json={"name": "项目甲"})
    assert r.status_code == 409
    assert "已存在" in r.json()["detail"]

    # 名字没变、只改描述：必须成功（排除自己那段逻辑对不对，全靠这后半条）
    r2 = client.patch(f"/api/projects/{b['id']}", json={"name": "项目乙", "description": "改描述"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["description"] == "改描述"


# ============================================================
# 5. 删除
# ============================================================
def test_delete_project(client):
    """
    删除应当返回 204（无响应体），并且删完之后查不到。

    【为什么是 204 而不是 200？】
        删除成功没什么可返回的，REST 规范用 204 No Content。
        注意 204 响应体必须是空的 —— 如果实现里 return 了个 dict，
        FastAPI 会报错或者返回不符合规范的响应。
    """
    created = _create_project(client, "待删项目")
    pid = created["id"]

    r = client.delete(f"/api/projects/{pid}")

    assert r.status_code == 204
    assert r.text == ""       # 204 不能有响应体

    # 副作用检查：真的删掉了
    assert client.get(f"/api/projects/{pid}").status_code == 404


def test_delete_missing_project(client):
    """删一个不存在的项目，返回 404，而不是默默成功。"""
    r = client.delete("/api/projects/9999")

    assert r.status_code == 404


def test_delete_project_cascades_cases(client):
    """
    删项目时，它下面的用例必须被连带删掉 —— 验证 models.py 里的 cascade 配对了。

    【这是四张表里最容易出脏数据的地方】
        Project.cases 配了 cascade="all, delete-orphan"。
        如果哪天有人手滑把这行删了，删项目时会有两种后果：
            a. 数据库外键约束直接报错，删除失败
            b. 外键没生效的话，留下一个"孤儿用例"，列表里还能查到，
               但它指向的项目已经没了，点进去就是 404

        两种都是线上事故。手工测试时很容易漏 ——
        因为大多数人删项目时项目下面本来就没什么用例。
        这条测试专门造了两条用例再删，堵住这个漏。
    """
    created = _create_project(client, "带用例的项目")
    pid = created["id"]

    # 造两条挂在它下面的用例
    for i in range(2):
        r = client.post(
            "/api/cases",
            json={"project_id": pid, "title": f"用例{i}", "url": "/ping"},
        )
        assert r.status_code == 201, f"建用例失败：{r.text}"

    # 删之前确认用例确实存在
    assert client.get(f"/api/cases?project_id={pid}").json()["total"] == 2

    # 删项目
    assert client.delete(f"/api/projects/{pid}").status_code == 204

    # 删之后：用例应该一条不剩
    remaining = client.get(f"/api/cases?project_id={pid}").json()
    assert remaining["items"] == [], f"删项目后仍残留用例：{remaining['items']}"
    assert remaining["total"] == 0
