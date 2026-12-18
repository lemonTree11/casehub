"""executions 加操作人 user_id 和 username

Revision ID: 288e9f882cc7
Revises: 2357a4e03d9c
Create Date: 2026-12-18 11:22:19.140327

【这个迁移在做什么】
    给 executions 表加"谁跑的"两列。

【为什么 user_id 允许 NULL，而 username 是 NOT NULL + 默认空串】
    - user_id 允许 NULL：这个功能上线之前的历史记录不知道自己是谁跑的，
      硬填一个假的 user_id 等于伪造数据。NULL 才诚实地表示"未记录"。
    - username 是 NOT NULL：字符串列给个 DEFAULT '' 就能给历史行填上空值，
      不必允许 NULL —— 前端拿到空串显示"—"，比多一种 None 分支简单。

【为什么用 batch_alter_table】
    SQLite 不支持 `ALTER TABLE ... ADD COLUMN ... NOT NULL DEFAULT ''` 之后
    再重建索引这一套组合动作（尤其涉及索引时）。batch 模式会先把表复制成
    临时表、按新结构建好、把数据搬过去、再改名 —— 对外表现和普通 ALTER 一样。
    这是 alembic 专门为 SQLite 准备的兼容模式（env.py 里 render_as_batch=True
    让 autogenerate 自动写成这种形式）。
    代价是表大时比较慢（要整体复制一遍），43 条记录可以忽略。

【为什么 user_id 还建了索引】
    以后的常见查询是"看某个用户跑了哪些执行记录"，按 user_id 过滤要能走索引。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '288e9f882cc7'
down_revision: Union[str, Sequence[str], None] = '2357a4e03d9c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('executions', schema=None) as batch_op:
        # 老记录保持 NULL（未记录），新记录由业务代码写入
        batch_op.add_column(sa.Column('user_id', sa.Integer(), nullable=True))
        # 名字快照。server_default 让已有的 43 行也能落上 ''，不会因为 NOT NULL 而失败
        batch_op.add_column(sa.Column('username', sa.String(length=50), server_default='', nullable=False))
        batch_op.create_index(batch_op.f('ix_executions_user_id'), ['user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('executions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_executions_user_id'))
        batch_op.drop_column('username')
        batch_op.drop_column('user_id')
