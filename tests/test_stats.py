"""
tests/test_stats.py —— 项目统计接口测试：GET /api/projects/{id}/stats

【这个接口为什么最需要测试】
    它不改数据，只"算数"。而算数最怕的是**口径不一致**：
    同一个页面上的两个数字，如果用不同口径算出来，用户会觉得系统有病。

    这个接口里有两套口径，必须分清：

        last_pass / last_fail / pass_rate
            → 按"每条用例最近一次执行"算
            → 回答"现在健康度怎么样"

        trend
            → 按天统计，当天所有执行都计入
            → 回答"这几天稳不稳定"

    举例说明为什么必须分开：
        一条用例昨天跑了 5 次全挂，今天修好跑 1 次通过。
        · 按"最近一次"算：通过率 100%（现在它是好的）
        · 按天算：昨天 0%，今天 100%

        如果混用，就会出现"当前通过率 100%，但总共跑了 6 次只过 1 次"这种
        看起来自相矛盾的数字。测试要把两套口径分别钉死。

【造数据说明】
    统计依赖历史执行记录，而这些记录的 executed_at 是"插入时的当前时间"。
    要测"按天聚合"就必须能指定日期，所以这里全部用 db fixture 直接写记录，
    显式传 executed_at（它会覆盖数据库的默认值）。
"""

import itertools
from datetime import datetime, timedelta

from app.models import Case, Execution, Project

_project_seq = itertools.count(1)


# ============================================================
# 造数据
# ============================================================
def _seed_project(db, n_cases: int = 0, priorities=None) -> tuple[Project, list[Case]]:
    """
    直接建项目和用例，返回（项目, 用例列表）。

    【为什么用 db 而不是调接口】
        统计测试的重点是"怎么算"，不是"怎么建"。
        走接口建项目要多好几步、还多几十毫秒，
        而且建出来的东西和直接写库完全一样。
        造数据的手段可以随便选，被验证的动作才必须走真实路径。
    """
    project = Project(name=f"统计项目-{next(_project_seq)}")
    db.add(project)
    db.flush()

    cases = []
    for i in range(n_cases):
        priority = priorities[i] if priorities else "P2"
        case = Case(project_id=project.id, title=f"用例{i}", url="/ping", priority=priority)
        db.add(case)
        cases.append(case)

    db.commit()
    return project, cases


def _add_execution(db, case_id: int, passed: bool, at: datetime | None = None) -> Execution:
    """
    给某条用例加一条执行记录。

    at 显式传时间时，会覆盖 models.py 里 executed_at 的 server_default。
    这是"造历史数据"的唯一办法 —— 否则所有记录都是"现在"，
    按天聚合永远只有一个点。
    """
    record = Execution(
        case_id=case_id,
        passed=passed,
        reason="全部断言通过" if passed else "状态码不符",
        expected_status=200,
        actual_status=200 if passed else 500,
        elapsed_ms=10,
    )
    if at is not None:
        record.executed_at = at
    db.add(record)
    db.commit()
    return record


# ============================================================
# 一、边界
# ============================================================
def test_stats_project_not_found(client):
    """
    统计一个不存在的项目：404，而不是"通过率 0%"。

    【为什么这条不能省】
        统计接口最容易写成"查不到数据就返回 0"，
        那样前端会显示"这个项目通过率 0%，红一片"，用户以为全挂了，
        实际是项目 id 错了。404 才说得清。
    """
    r = client.get("/api/projects/9999/stats")

    assert r.status_code == 404
    assert r.json()["detail"] == "项目不存在"


def test_stats_empty_project(client, db):
    """
    空项目的统计必须是"全零"，而不是报错或 None。

    【注意 pass_rate 是 0.0 不是 None】
        前端要拿它渲染进度条宽度（width: {pass_rate * 100}%）。
        如果是 None，JS 里 null * 100 = 0，看起来也行，
        但 JSON 里出现 null 说明类型不稳定，属于契约问题。
        这里明确要求 0.0。
    """
    project, _ = _seed_project(db, 0)

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["total_cases"] == 0
    assert data["never_run"] == 0
    assert data["last_pass"] == 0
    assert data["last_fail"] == 0
    assert data["pass_rate"] == 0.0
    assert data["priority_breakdown"] == {}
    assert data["trend"] == []


def test_stats_never_run(client, db):
    """
    有用例但从没跑过：never_run 等于用例总数，通过率 0。

    【never_run 这个字段的用途】
        它是"待办清单"：前端可以显示"还有 5 条用例从没跑过"，
        提示用户去补跑。如果这个数算错，用户会以为都覆盖到了。
    """
    project, _ = _seed_project(db, 3)

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["total_cases"] == 3
    assert data["never_run"] == 3
    assert data["last_pass"] == 0
    assert data["last_fail"] == 0
    assert data["pass_rate"] == 0.0


# ============================================================
# 二、核心口径：每条用例只认最近一次
# ============================================================
def test_stats_counts_only_latest_execution(client, db):
    """
    同一条用例跑了很多次，只按**最后一次**计入通过率。

    【这是本文件最重要的一条】
        造一条用例，先失败 3 次，最后成功 1 次。
        正确结果：last_pass=1、last_fail=0、pass_rate=1.0。

        如果实现里用的是"所有执行记录"而不是"最近一次"：
            last_pass 会是 1，last_fail 会是 3，pass_rate 变成 0.25。
            页面就会显示"通过率 25%"，尽管现在这条用例是好的 ——
            用户看到这个数字会以为系统坏了。

        这个 bug 在手工测试时很难发现：
        你得先造一堆失败历史、再跑一次成功，然后去核对数字。
        自动化一条就测完了。
    """
    project, cases = _seed_project(db, 1)
    cid = cases[0].id

    base = datetime(2026, 12, 1, 9, 0, 0)
    _add_execution(db, cid, passed=False, at=base)
    _add_execution(db, cid, passed=False, at=base + timedelta(minutes=1))
    _add_execution(db, cid, passed=False, at=base + timedelta(minutes=2))
    _add_execution(db, cid, passed=True, at=base + timedelta(minutes=3))

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["last_pass"] == 1
    assert data["last_fail"] == 0
    assert data["pass_rate"] == 1.0
    assert data["never_run"] == 0


def test_stats_latest_is_by_id_not_by_time(client, db):
    """
    "最近一次"是按执行记录 id 最大值判断的，不是按 executed_at 排序。

    【为什么值得单独说明】
        实现里用的是：
            select(func.max(Execution.id)).group_by(Execution.case_id)
        id 是自增的，插入晚的 id 一定更大，所以"最大 id = 最近一次"。

        但如果有人觉得自己更聪明，改成按 executed_at 排序，
        遇到"补录历史数据"（手工插一条 executed_at 是上周的记录）就会错：
        id 更大但时间更早的记录会被当成"最近一次"。

        这条测试造了一个"id 大但时间早"的记录，
        确保实现仍然按 id 判断 —— 按 id 才是对的，
        因为它反映的是"这条记录是什么时候被写进来的"。
    """
    project, cases = _seed_project(db, 1)
    cid = cases[0].id

    # 先插一条"时间较晚但 id 较小"的失败记录
    _add_execution(db, cid, passed=False, at=datetime(2026, 12, 10, 9, 0, 0))
    # 再插一条"时间较早但 id 更大"的通过记录（模拟补录）
    _add_execution(db, cid, passed=True, at=datetime(2026, 12, 1, 9, 0, 0))

    data = client.get(f"/api/projects/{project.id}/stats").json()

    # 按 id 判断 → 后插入的那条（通过）算数
    assert data["last_pass"] == 1
    assert data["pass_rate"] == 1.0


def test_stats_pass_rate_rounding(client, db):
    """
    通过率保留 4 位小数：3 条用例过 2 条 → 0.6667。

    【为什么是 4 位】
        0.6666666... 这种无限小数直接塞进 JSON，
        前端再乘 100 显示成 66.66666666666667% —— 又丑又不稳定。
        接口层先 round(…, 4)，前端自己决定显示几位。
        数据精度和展示格式分开，是接口设计的常规做法。
    """
    project, cases = _seed_project(db, 3)

    _add_execution(db, cases[0].id, passed=True)
    _add_execution(db, cases[1].id, passed=True)
    _add_execution(db, cases[2].id, passed=False)

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["last_pass"] == 2
    assert data["last_fail"] == 1
    assert data["pass_rate"] == 0.6667


def test_stats_never_run_after_partial_run(client, db):
    """
    5 条用例，只跑了 2 条 → never_run=3。

    【这个数字经常被算错】
        有人会用 total_cases - last_pass - last_fail 来算，
        在"只跑了一部分"的情况下碰巧对；
        但如果某条用例跑了却因为异常没落库，就错了。
        实现里是 total - len(latest)（latest = 有执行记录的用例集合），
        语义更直接："从没有过执行记录的用例数"。
    """
    project, cases = _seed_project(db, 5)

    _add_execution(db, cases[0].id, passed=True)
    _add_execution(db, cases[1].id, passed=False)

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["total_cases"] == 5
    assert data["never_run"] == 3
    assert data["last_pass"] == 1
    assert data["last_fail"] == 1


# ============================================================
# 三、优先级分布
# ============================================================
def test_stats_priority_breakdown(client, db):
    """
    按优先级统计用例条数。

    【这个字段给谁用】
        页面上的"P0: 3 条 / P1: 5 条 / P2: 8 条"这种小标签。
        P0 是冒烟必跑，用户要一眼知道有多少条 P0 —— 决定要不要现在跑。
    """
    project, _ = _seed_project(
        db, 5, priorities=["P0", "P0", "P1", "P2", "P2"]
    )

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert data["priority_breakdown"] == {"P0": 2, "P1": 1, "P2": 2}


def test_stats_priority_breakdown_only_counts_own_cases(client, db):
    """
    优先级分布只统计本项目，别的项目的用例不能混进来。
    """
    p1, _ = _seed_project(db, 2, priorities=["P0", "P0"])
    p2, _ = _seed_project(db, 3, priorities=["P1", "P1", "P1"])

    data = client.get(f"/api/projects/{p1.id}/stats").json()

    assert data["priority_breakdown"] == {"P0": 2}


# ============================================================
# 四、趋势（按天聚合）
# ============================================================
def test_stats_trend_grouped_by_day(client, db):
    """
    同一天的多次执行合并成一个点：total 累加、passed 累加、pass_rate 相除。

    【注意这是"按天"而不是"按用例"】
        和上面的 last_pass 口径完全不同：
        一条用例今天跑 3 次（挂、挂、过），
        trend 里今天这个点是 total=3 / passed=1 / pass_rate=0.3333，
        而 last_pass 那边是 passed=1 / pass_rate=1.0。
        两个数字都对，只是回答的问题不同。
    """
    project, cases = _seed_project(db, 1)
    cid = cases[0].id

    day = datetime(2026, 12, 1, 9, 0, 0)
    _add_execution(db, cid, passed=False, at=day)
    _add_execution(db, cid, passed=False, at=day + timedelta(hours=1))
    _add_execution(db, cid, passed=True, at=day + timedelta(hours=2))

    data = client.get(f"/api/projects/{project.id}/stats").json()

    assert len(data["trend"]) == 1
    point = data["trend"][0]
    assert point["date"] == "2026-12-01"
    assert point["total"] == 3
    assert point["passed"] == 1
    assert point["pass_rate"] == 0.3333


def test_stats_trend_multiple_days_sorted(client, db):
    """多天的点按日期升序排列（前端画折线图，顺序错了线就乱了）。"""
    project, cases = _seed_project(db, 1)
    cid = cases[0].id

    _add_execution(db, cid, passed=True, at=datetime(2026, 12, 3, 9, 0, 0))
    _add_execution(db, cid, passed=True, at=datetime(2026, 12, 1, 9, 0, 0))
    _add_execution(db, cid, passed=False, at=datetime(2026, 12, 2, 9, 0, 0))

    trend = client.get(f"/api/projects/{project.id}/stats").json()["trend"]

    assert [p["date"] for p in trend] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert [p["pass_rate"] for p in trend] == [1.0, 0.0, 1.0]


def test_stats_trend_limits_to_seven_days(client, db):
    """
    有 8 天数据时，只返回最近 7 天。

    【为什么要限】
        趋势图放在页面上高度有限，塞 30 个点挤成一团看不清。
        7 天正好覆盖"最近一周"，是产品上最常用的窗口。

    【测的是什么】
        实现里用的是 rows[-7:]（Python 切片），
        而不是 SQL 的 date('now','-7 days') —— 后者绑死 SQLite 语法。
        这条测试造 8 天，断言最早那天被裁掉、剩下的是最新的 7 天。

        如果哪天有人把切片写成 rows[:7]（取前 7 个），
        结果就是"最老的 7 天"，看起来也有 7 个点，
        但全是过时数据 —— 这条测试能立刻发现。
    """
    project, cases = _seed_project(db, 1)
    cid = cases[0].id

    start = datetime(2026, 12, 1, 9, 0, 0)
    for offset in range(8):
        _add_execution(db, cid, passed=True, at=start + timedelta(days=offset))

    trend = client.get(f"/api/projects/{project.id}/stats").json()["trend"]

    assert len(trend) == 7
    # 最早的一天（12-01）被裁掉，剩下 12-02 ~ 12-08
    assert trend[0]["date"] == "2026-12-02"
    assert trend[-1]["date"] == "2026-12-08"


def test_stats_trend_ignores_other_projects(client, db):
    """
    趋势只统计本项目的执行记录。

    【这个 bug 的严重性】
        如果漏了 case_id 的过滤，页面上看到的会是"全站所有项目的执行趋势"。
        数据看起来更"热闹"，但完全没法用来判断这个项目的健康度。
    """
    p1, cases1 = _seed_project(db, 1)
    p2, cases2 = _seed_project(db, 1)

    day = datetime(2026, 12, 1, 9, 0, 0)
    _add_execution(db, cases1[0].id, passed=True, at=day)
    _add_execution(db, cases2[0].id, passed=False, at=day)
    _add_execution(db, cases2[0].id, passed=False, at=day)

    trend = client.get(f"/api/projects/{p1.id}/stats").json()["trend"]

    # 只剩本项目那一条记录
    assert len(trend) == 1
    assert trend[0]["total"] == 1
    assert trend[0]["passed"] == 1


# ============================================================
# 五、返回结构
# ============================================================
def test_stats_shape(client, db):
    """返回体字段和 ProjectStats 一致。"""
    project, _ = _seed_project(db, 1)

    data = client.get(f"/api/projects/{project.id}/stats").json()

    for key in (
        "project_id", "total_cases", "never_run", "last_pass",
        "last_fail", "pass_rate", "priority_breakdown", "trend",
    ):
        assert key in data, f"缺少字段 {key}"
    assert data["project_id"] == project.id