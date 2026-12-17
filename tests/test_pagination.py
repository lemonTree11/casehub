"""
tests/test_pagination.py —— 分页功能的专项测试。

【为什么单独一个文件】
    分页是三个列表接口（项目 / 用例 / 环境）共用的逻辑，
    放在 app/pagination.py 里统一实现。

    如果只在各自的接口测试里顺手验一两句，会漏掉最有杀伤力的那个 bug ——
    **total 用了全表条数而不是筛选后的条数**。
    这个 bug 的表现是：筛出 5 条，却显示"共 200 条、10 页"，
    用户翻到第 2 页发现全空，以为系统坏了。

    所以这里集中把分页的六个边界钉死：
        1. 默认值（不传参数时是什么行为）
        2. 切分正确（页与页不重叠、不遗漏）
        3. total 是筛选后的数（最容易错的一条）
        4. pages 向上取整
        5. 越界（页码超过总页数）
        6. 参数非法（0、负数、超上限）

【造数据的量】
    用 25 条 + 每页 10 条，刚好切出 3 页（10/10/5）。
    故意不取整，是为了验证最后一页"不满"时怎么算 ——
    如果造 20 条刚好整两页，向上取整的写法错了也看不出来。
"""

import itertools

import pytest

_project_seq = itertools.count(1)


def _make_cases(client, n: int, project_id: int | None = None) -> int:
    """
    造 n 条用例，返回所属项目 id。

    标题带序号（用例00、用例01…），方便断言"这一页到底是哪几条"。
    zfill(2) 让 0-9 补成 00-09，保证按字符串排序时顺序和数字一致 ——
    不补零的话"用例10"会排在"用例2"前面，断言写起来容易出错。
    """
    if project_id is None:
        project_id = client.post(
            "/api/projects", json={"name": f"分页项目-{next(_project_seq)}"}
        ).json()["id"]

    for i in range(n):
        r = client.post(
            "/api/cases",
            json={"project_id": project_id, "title": f"用例{i:02d}", "url": f"/api/x{i}"},
        )
        assert r.status_code == 201, r.text

    return project_id


# ============================================================
# 一、默认值
# ============================================================
def test_default_page_and_size(client):
    """
    不传 page / page_size 时：第 1 页、每页 20 条。

    【为什么默认值是 20】
        太小（比如 5）翻页太频繁；太大（比如 500）等于没分页。
        20 是"一屏能看完、又不至于翻太多次"的折中。

    这条测试的意义：默认值写错了，前端不传参数时行为就变了，
    而前端**永远不传** page_size —— 它只用接口给的默认值。
    """
    _make_cases(client, 3)

    data = client.get("/api/cases").json()

    assert data["page"] == 1
    assert data["page_size"] == 20
    assert len(data["items"]) == 3
    assert data["total"] == 3


def test_default_size_truncates_when_more_than_20(client):
    """
    25 条数据、不传 page_size：第 1 页只给 20 条，不是 25 条。

    【这条防什么】
        防止有人把 limit 写漏了 —— 漏了就是"分页参数收下了但没用"，
        返回全量数据，接口看起来正常，实际等于没分页。
    """
    _make_cases(client, 25)

    data = client.get("/api/cases").json()

    assert len(data["items"]) == 20
    assert data["total"] == 25
    assert data["pages"] == 2


# ============================================================
# 二、切分正确性
# ============================================================
def test_pages_do_not_overlap_or_skip(client):
    """
    【分页最核心的一条】把所有页拼起来，必须等于完整列表，不多不少。

    这是分页正确性的数学定义：
        第1页 + 第2页 + 第3页 == 全部 25 条，且没有重复。

    【为什么这条比"每页条数对不对"更重要】
        只验每页条数，抓不到这个经典 bug：
        排序不稳定时（比如只按 created_at 排序，且多条时间相同），
        同一条数据可能在第 1 页和第 2 页都出现，
        而另一条数据一页都没出现 —— 用户永远看不到它。

        把三页拼起来去重后和 25 比对，这个 bug 立刻暴露。
    """
    _make_cases(client, 25)

    collected = []
    for page in (1, 2, 3):
        r = client.get(f"/api/cases?page={page}&page_size=10")
        collected.extend(item["id"] for item in r.json()["items"])

    assert len(collected) == 25, "三页拼起来条数不对"
    assert len(set(collected)) == 25, "有重复数据（排序不稳定导致的翻页重复）"


def test_last_page_is_partial(client):
    """
    25 条、每页 10 条：第 3 页只有 5 条。

    【这条防什么】
        防止最后一页的 limit 写死成 page_size 后，因为数据不够而报错；
        也顺手确认 offset 算对了 —— offset 错了第 3 页会是 5 条但内容不对。
    """
    _make_cases(client, 25)

    third = client.get("/api/cases?page=3&page_size=10").json()

    assert len(third["items"]) == 5
    assert third["page"] == 3


def test_order_is_stable_across_pages(client):
    """
    用例列表是 id 倒序，分页后第 1 页必须是最新的那一批。

    【这条锁的是"排序和分页的先后顺序"】
        正确做法：先 order_by 再 offset/limit。
        如果写反了（或某次重构把 order_by 挪到 paginate 之后），
        取到的是"随机的 10 条"，再对这 10 条排序 ——
        看起来也是倒序，但内容是错的，而且每次刷新都不一样。

        断言方式：第 1 页的首条应该是最后建的那条（用例24）。
    """
    _make_cases(client, 25)

    first = client.get("/api/cases?page=1&page_size=10").json()

    assert first["items"][0]["title"] == "用例24"
    # 第 2 页从"用例14"开始（倒序第 11 条）
    second = client.get("/api/cases?page=2&page_size=10").json()
    assert second["items"][0]["title"] == "用例14"


# ============================================================
# 三、total 必须是筛选后的数（最容易错）
# ============================================================
def test_total_respects_filter(client):
    """
    【本文件最重要的一条】total 必须是"筛选后的条数"，不是全表条数。

    造两个项目：A 有 5 条、B 有 20 条（全表 25 条）。
    请求 ?project_id=A 时：
        正确：total=5，pages=1
        错误：total=25，pages=2 ← 前端会渲染出第 2 页，点进去全空

    【这个 bug 为什么容易出】
        最直觉的写法是先 count 全表、再去筛数据，
        而正确写法是"把筛选条件一起带进 count"。
        pagination.py 里用 `select(count).select_from(stmt.subquery())`，
        stmt 已经带了 where，所以条件自动继承 —— 这就是为什么 count 要基于子查询，
        而不是写 `select(func.count(Case.id))`。

    这条测试在实现写错时会立刻红，是分页功能的哨兵。
    """
    pid_a = _make_cases(client, 5, project_id=None)
    pid_b = _make_cases(client, 20)

    data = client.get(f"/api/cases?project_id={pid_a}&page=1&page_size=10").json()

    assert data["total"] == 5, "total 用成了全表条数"
    assert data["pages"] == 1
    assert len(data["items"]) == 5
    assert all(c["project_id"] == pid_a for c in data["items"])


def test_total_respects_multiple_filters(client):
    """
    多个筛选条件叠加时，total 也要跟着缩小。

    project_id + priority 同时传，total 必须是两个条件交集后的条数。
    这条是上一条的加强版：验证 count 继承的是"完整的 where"，
    而不是只继承了第一个条件。
    """
    pid = _make_cases(client, 10)
    # 再给这个项目造 3 条 P0
    for i in range(3):
        client.post(
            "/api/cases",
            json={"project_id": pid, "title": f"冒烟{i}", "url": "/s", "priority": "P0"},
        )

    data = client.get(f"/api/cases?project_id={pid}&priority=P0").json()

    assert data["total"] == 3
    assert len(data["items"]) == 3


def test_total_respects_keyword(client):
    """
    关键词筛选时 total 同样要收缩 —— 前端搜索框直接依赖这个行为。

    【为什么这条要单独写】
        前端"共 N 条"显示的是接口返回的 total。
        如果 count 漏了 keyword 条件，搜索"登录"时列表只有 3 条，
        标题却显示"共 13 条"，用户会以为还有 10 条没显示出来。

        这里也顺带验证了中文参数能正常传：
        keyword=登录 是 URL 里的原始中文，TestClient 会正确编码，
        后端 ilike 匹配中文标题没问题。如果哪天有人把参数改成
        latin-1 解码之类的写法，这条会立刻红。
    """
    pid = _make_cases(client, 10)      # 标题是"用例00"~"用例09"，不含"登录"
    for i in range(3):
        client.post(
            "/api/cases",
            json={"project_id": pid, "title": f"用户登录接口{i}", "url": "/login"},
        )

    data = client.get(f"/api/cases?project_id={pid}&keyword=登录").json()

    assert data["total"] == 3, "total 没跟着关键词收缩"
    assert len(data["items"]) == 3
    assert all("登录" in c["title"] for c in data["items"])


# ============================================================
# 四、总页数
# ============================================================
@pytest.mark.parametrize(
    "n_cases,page_size,expected_pages",
    [
        (1, 10, 1),     # 1 条 → 1 页
        (10, 10, 1),    # 正好整除 → 1 页（不是 2 页）
        (11, 10, 2),    # 多 1 条 → 2 页（向上取整）
        (20, 10, 2),    # 正好整除 → 2 页
        (25, 10, 3),    # 25 条 → 3 页
    ],
)
def test_pages_rounds_up(client, n_cases, page_size, expected_pages):
    """
    总页数必须向上取整，且整除时**不能**多算一页。

    【这条专治两种写法错误】
        1. 用 n // page_size：25//10=2，但实际需要 3 页 → 少一页，最后一页的数据看不到
        2. 用 n // size + 1：10/10=1+1=2 页，但实际只有 1 页 → 多出一个空页

        正确写法 (n + size - 1) // size 在两个边界上都对：
            10 条：(10+9)//10 = 1 ✓
            11 条：(11+9)//10 = 2 ✓

    用 parametrize 一次覆盖五个边界，比写五个函数清爽，
    失败时 pytest 会告诉你具体是哪组数据不对。
    """
    _make_cases(client, n_cases)

    data = client.get(f"/api/cases?page_size={page_size}").json()

    assert data["pages"] == expected_pages


# ============================================================
# 五、越界
# ============================================================
def test_page_beyond_last_returns_empty(client):
    """
    请求第 99 页（只有 3 页）：items 为空，但 total 仍是真实总数。

    【为什么不报 404】
        页码越界不是"资源不存在"，而是"这一页没有数据"。
        返回空 items + 正确的 total，前端就知道该跳回最后一页；
        如果回 404，前端要额外判断"是页码错了还是接口挂了"，更麻烦。

        这也是 REST 的常见约定：集合资源存在，只是子集为空。
    """
    _make_cases(client, 25)

    data = client.get("/api/cases?page=99&page_size=10").json()

    assert data["items"] == []
    assert data["total"] == 25
    assert data["pages"] == 3
    assert data["page"] == 99      # 原样回显请求的页码，不偷偷改成最后一页


# ============================================================
# 六、参数校验
# ============================================================
@pytest.mark.parametrize(
    "query",
    [
        "page=0",           # 页码从 1 开始，0 非法
        "page=-1",          # 负数非法
        "page_size=0",      # 每页 0 条没有意义
        "page_size=101",    # 超过上限 100
        "page=abc",         # 不是数字
    ],
)
def test_invalid_pagination_params_rejected(client, query):
    """
    非法分页参数一律 422，不能"悄悄纠正"成合法值。

    【为什么 422 而不是自动纠正】
        有人觉得传 page=0 就当成 1 更"友好"。但那样调用方永远发现不了自己写错了，
        前端传错参数时会得到"看起来正常但页码不对"的结果，排查更费劲。

        FastAPI 的 Query(ge=1, le=100) 自动完成校验，非法值在进业务代码之前就被拦掉，
        所以这里断言 422 即可 —— 顺便验证了那两道边界确实声明上了。

    【page_size=101 那条为什么重要】
        如果只写了 ge=1 而忘了 le=100，这一条会红。
        "没有上限"等于"分页可以被一个参数关掉"，是最实际的安全隐患。
    """
    r = client.get(f"/api/cases?{query}")

    assert r.status_code == 422


# ============================================================
# 七、三个列表接口结构一致
# ============================================================
@pytest.mark.parametrize(
    "path",
    ["/api/projects", "/api/cases", "/api/environments"],
)
def test_all_list_endpoints_share_same_shape(client, path):
    """
    项目 / 用例 / 环境三个列表接口，返回结构必须完全一致。

    【为什么要一致】
        前端三个地方都要取列表：
            this.projects     = (await api('/api/projects')).items
            this.cases        = (await api('/api/cases?...')).items
            this.environments = (await api('/api/environments')).items

        如果其中一个还是纯数组，就得写 if 判断"这个是不是分页"，
        以后每加一个列表接口都要重新确认一遍结构，很容易错。
        一致性本身就是一种契约。
    """
    data = client.get(path).json()

    assert set(data.keys()) == {"items", "total", "page", "page_size", "pages"}
    assert isinstance(data["items"], list)
    assert data["page"] == 1
    assert data["page_size"] == 20