"""
app/pagination.py —— 列表分页的公共实现。

【为什么单独一个文件】
    三个列表接口（项目 / 用例 / 环境）都要分页，逻辑一模一样：
    先数总数、再取当前页、最后算总页数。
    抄三遍不仅啰嗦，更麻烦的是——将来改分页规则（比如加"最大页码限制"），
    得记着改三个地方，漏一个就出现"其中一个接口行为不一样"的怪事。

【分页必须查两次数据库，这是无法避免的】
    第一次：SELECT count(*)              只为了知道总数（算总页数要用）
    第二次：SELECT ... LIMIT 20 OFFSET 40  真正取这一页的数据

    有人想"一次查完再在 Python 里切片"，那等于把所有数据都读进内存，
    数据一多就崩 —— 正是分页要解决的问题，所以不能这么干。

【为什么 count 要基于 subquery】
    count 必须带上和列表一样的筛选条件。比如"按项目 1 筛出 34 条"，
    总数就该是 34，而不是全表 200 条。
    做法是把已拼好 where 的语句当子查询：SELECT count(*) FROM (你的查询) ——
    这样筛选条件自动被继承，不用把 where 再抄一遍。
"""

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

# 分页参数的默认值与上限。
# 定义成常量，让三个路由的 /docs 说明和边界值不会各写各的。
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def paginate(
    db: Session,
    stmt: Select,
    page: int,
    page_size: int,
) -> dict:
    """
    对任意 select 语句做分页。

    参数：
        db        数据库会话
        stmt      已经拼好 where 和 order_by 的查询语句
                  （排序由调用方决定，因为不同接口排序规则不同：
                    项目按 id 升序、用例按 id 倒序）
        page      第几页，从 1 开始（路由层已用 ge=1 保证不会是 0 或负数）
        page_size 每页几条（路由层已用 le=MAX_PAGE_SIZE 卡住上限）

    返回：
        一个 dict，字段和 schemas.Page 完全对应。
        FastAPI 会拿它按 response_model 做校验和序列化，所以这里返回 dict 就够，
        不用手动构造 Page 对象。
    """
    # ---- 第一步：数总数 ----
    # stmt.order_by(None) 把排序去掉。理由有两个：
    #   1. 排序对 count 毫无意义，白白让数据库多做工
    #   2. 某些数据库（如 MySQL）不允许子查询里带 ORDER BY，去掉才能通用
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = db.scalar(count_stmt) or 0     # 空表时返回 0；or 0 再兜一层 None

    # ---- 第二步：取当前页 ----
    # offset 跳过前面 (page-1)*page_size 条，limit 只取这一页的量。
    # 例：page=2、page_size=20 → 跳过前 20 条，取第 21~40 条。
    items = db.scalars(
        stmt.offset((page - 1) * page_size).limit(page_size)
    ).all()

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        # 总页数向上取整：34 条、每页 20 → (34+19)//20 = 2 页。
        # 用整数除法 // 而不是 math.ceil，避免浮点误差。
        # total=0 时结果是 0 页（不是 1 页）—— 没数据就老实显示 0。
        "pages": (total + page_size - 1) // page_size,
    }
