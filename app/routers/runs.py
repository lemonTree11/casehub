"""
app/routers/runs.py —— 批量执行任务的状态查询。

这个文件只有一个接口：GET /api/runs/{run_id}。

【为什么单独一个文件，不塞进 projects.py】
    它是"按 run_id 查任务"，和 /api/projects/{id}/... 不是一个资源。
    路径前缀不同、生命周期不同（项目长期存在，任务跑完就过期），
    放一个文件反而要解释"为什么这个接口不属于任何一个项目"。

【这个接口被调用的频率很高】
    前端每 0.8 秒问一次，一次批量执行 100 条大约问 10 次左右。
    所以它必须极轻：只读一份内存里的字典快照，不碰数据库。
    如果哪天把任务状态改成落库，这个接口就会变成"每次轮询一次 SQL"，
    那时要重新考虑轮询间隔。
"""

from fastapi import APIRouter, Depends, HTTPException

from .. import tasks
from ..schemas import RunStatus
from ..security import get_current_user

# dependencies=[...]：和三个业务路由一样，整个文件要求登录。
# 注意：任务 id 是随机 uuid，理论上猜不到，但"猜不到"不能替代"要登录" ——
# 一个泄漏的 run_id 不该让匿名用户看到某人在跑哪些用例。
router = APIRouter(
    prefix="/api/runs",
    tags=["执行任务"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/{run_id}", response_model=RunStatus, summary="查询批量执行进度")
def get_run(run_id: str):
    """
    返回任务当前的状态快照。

    前端的使用姿势：
        1. POST /api/projects/{id}/run 拿到 run_id
        2. 立刻请求一次本接口（通常能看到 status="running"，偶尔还是 "pending"）
        3. 每 0.8 秒再来一次，直到 status 是 finished 或 failed
        4. 停止轮询，刷新用例列表和执行历史

    【为什么 404 有两种含义，却只给一个提示】
        任务不存在的原因可能是：
            a) run_id 输错 / 伪造
            b) 任务早就跑完，被清理掉了
            c) **服务重启了** —— 内存里的任务表整个消失
        对使用者来说这三种的处理方式一样：重新点一次"运行"。
        所以干脆合成一句话，把最常见的原因（重启）写在提示里。
    """
    data = tasks.snapshot(run_id)
    if data is None:
        raise HTTPException(
            status_code=404,
            detail="任务不存在或已过期（服务重启后进行中的任务会丢失，请重新执行）",
        )
    return RunStatus(**data)
