"""数据表模型。

两张表：
- projects：被测项目，一个项目下挂多条用例
- cases：接口测试用例

设计说明：
- headers / body 用 Text 存 JSON 字符串，不做结构化拆分，
  因为不同接口的请求体结构差异极大，硬套结构会被限死。
- expected_body 存"期望响应里包含的关键片段"，用于后续断言。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True, comment="项目名称")
    description: Mapped[str] = mapped_column(Text, default="", comment="项目描述")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    cases: Mapped[list["Case"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class Case(Base):
    __tablename__ = "cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(200), index=True, comment="用例标题")
    description: Mapped[str] = mapped_column(Text, default="", comment="用例说明")

    method: Mapped[str] = mapped_column(String(10), default="GET")
    url: Mapped[str] = mapped_column(String(500), comment="请求地址，支持 {base_url} 占位")
    headers: Mapped[str] = mapped_column(Text, default="{}", comment="请求头 JSON")
    body: Mapped[str] = mapped_column(Text, default="", comment="请求体")
    expected_status: Mapped[int] = mapped_column(Integer, default=200)
    expected_body: Mapped[str] = mapped_column(Text, default="", comment="期望响应包含的关键片段")
    priority: Mapped[str] = mapped_column(String(10), default="P2", comment="P0/P1/P2/P3")

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    project: Mapped["Project"] = relationship(back_populates="cases")
