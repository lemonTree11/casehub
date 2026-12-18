"""
app/tasks.py —— 后台批量执行：任务登记表 + 真正干活的那个函数。

【为什么需要这个文件】
    改之前，`POST /api/projects/{id}/run` 是同步的：请求进来，工作线程
    一条一条跑完所有用例才返回。10 条用例每条 1 秒，浏览器就要转 10 秒圈；
    100 条时会直接超时，用户以为点了没反应。

    改之后：
        请求进来 → 只做"登记任务 + 查用例 id 列表"，立刻返回 run_id（约 10 毫秒）
        后台线程 → 慢慢跑，边跑边更新进度
        前端     → 拿着 run_id 每 0.8 秒问一次"跑到哪了"

【任务状态存在哪里，以及为什么】
    存在这个模块的内存字典里（`_TASKS`），不落库。取舍：

    好处：零依赖、零迁移，看一眼就懂，重启前的那点记录本来也没有保留价值
    代价：
        1. 服务重启 → 所有进行中的任务消失（前端会拿到 404，需要提示"任务已丢失"）
        2. 多进程部署（uvicorn --workers 4）→ 各进程各有一份字典，
           请求打到别的 worker 就查不到任务。本项目单 worker，没这个问题
        3. 服务器崩溃 → 跑到一半的执行记录已经在库里了（逐条提交），不会丢

    真要做成生产级，就该落库（加一张 runs 表）+ 用 Celery/RQ 之类的队列。
    那属于"有多台机器要协同"的问题，现在一个人用，内存字典足够，
    而且能把"任务状态机"这件事本身看明白。

【线程安全】
    FastAPI 的 BackgroundTasks 对同步函数是扔到线程池里跑的，
    和主线程（处理请求的那个）会同时读写同一个 RunTask 对象。
    所以每次读写都套 `_LOCK`。不加锁的后果不是必然报错，而是
    "偶发读到 done=3 而 passed+failed=2"这种灵异数字，很难查。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select

from .database import SessionLocal
from .models import Case, Environment, Execution
from .runner import execute_case as run_case

# 任务状态的四个取值。用字符串而不是枚举，因为要直接塞进 JSON 给前端。
STATUS_PENDING = "pending"     # 已登记，还没开始
STATUS_RUNNING = "running"     # 正在跑
STATUS_FINISHED = "finished"   # 全部跑完（不代表全部通过）
STATUS_FAILED = "failed"       # 任务本身炸了（比如数据库连不上），不是"用例失败"


@dataclass
class RunTask:
    """一次批量执行的全部状态。字段就是前端进度条需要的全部信息。"""

    run_id: str
    project_id: int
    total: int                       # 计划跑多少条，登记时就定死
    env_id: int | None
    env_name: str

    # 操作人。登记任务时从请求线程里带过来，后台线程写执行记录时用它。
    # 后台线程没有请求上下文，拿不到 Depends 注入的 User —— 这是唯一能把"谁跑的"
    # 传到后台的办法。NULL 表示没有记录（理论上不会出现，只有老数据才是 None）。
    user_id: int | None = None
    username: str = ""

    status: str = STATUS_PENDING
    done: int = 0                    # 已完成条数（进度条分子）
    passed: int = 0
    failed: int = 0

    # 正在跑哪一条。前端显示"正在执行：查询用户详情"，比干转圈友好得多。
    # 跑完设为 None。
    current_case_title: str | None = None

    # 任务级错误（整个任务崩了的原因）。单条用例失败记在 failed 里，不进这里。
    error: str | None = None

    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None

    # 已跑完的用例明细，按执行顺序追加。
    # 【为什么要在这里存一份】
    #   同步时代前端直接拿 RunSummary.results 渲染明细表。改成异步后，
    #   执行历史已经逐条写进 executions 表了，但要让前端看到"本次这一跑"的明细，
    #   有两个选择：
    #     a) 前端跑完后对每条用例再查一次 /api/cases/{id}/executions —— N 次请求
    #     b) 后台顺手把结果留在任务对象上，轮询时一起返回 —— 0 次额外请求
    #   选 b。代价是占一点内存（一条结果几十字节），跑完的任务迟早会被清掉。
    #
    # 字段刻意和 schemas.RunCaseResult 对齐，但不含 response_body（完整响应体太大）。
    results: list[dict] = field(default_factory=list)


# 所有任务的登记表：run_id -> RunTask
_TASKS: dict[str, RunTask] = {}

# 保护 _TASKS 里所有 RunTask 的读写。
# 用的是模块级一把锁，不是每个任务一把 —— 任务量小，简单优先。
_LOCK = threading.Lock()


def _utcnow() -> datetime:
    """
    取"不带时区的 UTC 时间"。

    【为什么不直接 datetime.now()】
        models.py 里 created_at / executed_at 用的都是 CURRENT_TIMESTAMP，
        而 SQLite 的 CURRENT_TIMESTAMP 是 **UTC**。如果这里用本地时间（北京时间），
        同一张页面上就会出现"执行记录是 01:25、任务结束是 09:30"的错位。
        统一用 UTC，展示交给前端按需转换。
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_task(
    project_id: int,
    total: int,
    env_id: int | None,
    env_name: str,
    user_id: int | None = None,
    username: str = "",
) -> RunTask:
    """
    登记一个新任务，立刻返回（不执行任何用例）。

    run_id 用 uuid4 的十六进制前 12 位：够唯一、够短、URL 里好看。
    不用自增数字，是因为它只活一份进程内存，没有必要协调全局。
    """
    task = RunTask(
        run_id=uuid.uuid4().hex[:12],
        project_id=project_id,
        total=total,
        env_id=env_id,
        env_name=env_name,
        user_id=user_id,
        username=username,
    )
    with _LOCK:
        _TASKS[task.run_id] = task
    return task


def get_task(run_id: str) -> RunTask | None:
    """按 id 取任务。取不到返回 None（前端会收到 404）。"""
    with _LOCK:
        return _TASKS.get(run_id)


def snapshot(run_id: str) -> dict | None:
    """
    取任务的"快照"（普通 dict，已经复制出来）。

    【为什么不能直接把 RunTask 对象交给路由返回】
        dataclass 是可变的，后台线程随时在改它。
        如果序列化过程中后台正好改了 done 的值，就会出现
        "done=5 但 passed+failed=4"这种前后不一致的 JSON。
        再加一把锁、复制成 dict 再返回，就锁住了"读的一瞬间"的一致性。
    """
    with _LOCK:
        task = _TASKS.get(run_id)
        return asdict(task) if task else None


def run_batch(run_id: str, case_ids: list[int]) -> None:
    """
    真正干活的地方。由 BackgroundTasks 在响应发出之后调用。

    【为什么自己开 Session，不接收路由的 db】
        路由用的那个会话在响应返回后就 close 了，后台任务这时候才开始跑，
        拿着已关闭的会话去查库会直接报错。
        所以后台任务必须自己开、自己关（with 语句保证关）。

    【为什么逐条 commit，而不是最后一次性 commit】
        同步版本里"一次 commit"是对的：少写盘、事务原子。
        但改成异步后，一次性 commit 会导致 done 一直涨、数据库里却一条记录都没有，
        前端看着"跑完了 10 条"，去执行历史里翻却什么都没有 —— 中间状态是假的。
        逐条提交，进度和数据库才是同步的。代价是每条多一次 IO，
        对我们这点数据量完全不算事。
    """
    task = get_task(run_id)
    if task is None:                # 极端情况：任务刚建就被清掉了
        return

    db = SessionLocal()
    started = time.perf_counter()

    try:
        with _LOCK:
            task.status = STATUS_RUNNING
            task.started_at = _utcnow()

        # ---- 重新解析环境 ----
        # 不用请求时的对象：请求到执行之间隔了几毫秒，
        # 期间环境的域名完全可能被改掉，这里按 id 取最新值。
        environment: Environment | None = None
        if task.env_id is not None:
            environment = db.get(Environment, task.env_id)
        if environment is None:
            environment = db.scalar(
                select(Environment).where(Environment.is_default.is_(True))
            )

        base_url = environment.base_url if environment else None
        common_headers = environment.headers if environment else None
        # 环境名以"执行时"的为准，和单条执行的落库口径一致
        env_id = environment.id if environment else None
        env_name = environment.name if environment else ""

        for case_id in case_ids:
            case = db.get(Case, case_id)

            # 用例在排队期间被删了。算一条失败而不是静默跳过：
            # total 是登记时定死的，done 必须往上走，否则进度条永远差一格。
            if case is None:
                with _LOCK:
                    task.done += 1
                    task.failed += 1
                    task.results.append(
                        {
                            "case_id": case_id,
                            "title": f"用例 #{case_id}（执行期间已被删除）",
                            "passed": False,
                            "reason": "用例在排队期间被删除，未能执行",
                            "actual_status": None,
                            "elapsed_ms": 0,
                            "error": None,
                        }
                    )
                continue

            with _LOCK:
                task.current_case_title = case.title

            # runner 保证不抛异常（超时、连不上都变成 outcome 里的 error 字段）
            outcome = run_case(case, base_url=base_url, common_headers=common_headers)

            db.add(
                Execution(
                    case_id=case.id,
                    env_id=env_id,
                    env_name=env_name,
                    # 操作人从任务上取（登记时由请求线程带过来的）
                    user_id=task.user_id,
                    username=task.username,
                    passed=outcome["passed"],
                    reason=outcome["reason"],
                    expected_status=outcome["expected_status"],
                    actual_status=outcome["actual_status"],
                    elapsed_ms=outcome["elapsed_ms"],
                    response_body=outcome["response_body"],
                    error=outcome["error"],
                )
            )
            db.commit()      # 逐条提交，理由见上面函数说明

            with _LOCK:
                task.done += 1
                if outcome["passed"]:
                    task.passed += 1
                else:
                    task.failed += 1
                # 明细和执行计数在**同一把锁**里追加，
                # 保证任何一次轮询看到的都是"done 涨了、明细也长了"的同一个瞬间，
                # 不会出现 done=3 而 results 只有 2 条的中间态。
                task.results.append(
                    {
                        "case_id": case.id,
                        "title": case.title,
                        "passed": outcome["passed"],
                        "reason": outcome["reason"],
                        "actual_status": outcome["actual_status"],
                        "elapsed_ms": outcome["elapsed_ms"],
                        "error": outcome["error"],
                    }
                )

        with _LOCK:
            task.status = STATUS_FINISHED
            task.current_case_title = None
            task.finished_at = _utcnow()
            task.duration_ms = int((time.perf_counter() - started) * 1000)

    except Exception as exc:  # noqa: BLE001
        # 任务级失败：比如数据库被锁、磁盘满。
        # 注意要 rollback：不 rollback 的话会话带着"未提交的脏状态"，
        # 接下来的 close 会连带丢弃别人的改动。
        db.rollback()
        with _LOCK:
            task.status = STATUS_FAILED
            task.error = str(exc) or exc.__class__.__name__
            task.current_case_title = None
            task.finished_at = _utcnow()
            task.duration_ms = int((time.perf_counter() - started) * 1000)
    finally:
        db.close()
