"""请求/响应模型（Pydantic）。

这一层负责"接口的输入输出长什么样"：
- xxxCreate：前端传进来时校验
- xxxOut：返回给前端时序列化
- xxxUpdate：部分更新，字段都可选

和 models.py 的区别很重要：
- models.py 是"数据库里怎么存"
- schemas.py 是"接口上怎么传"
两者分开，改数据库结构时不会直接影响接口契约。
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


# ---------- 项目 ----------
class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="项目名称")
    description: str = Field("", description="项目描述")


class ProjectUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    created_at: datetime


# ---------- 用例 ----------
class CaseCreate(BaseModel):
    project_id: int
    title: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    method: str = Field("GET", description="GET/POST/PUT/DELETE/PATCH")
    url: str = Field(..., min_length=1, max_length=500)
    headers: str = "{}"
    body: str = ""
    expected_status: int = 200
    expected_body: str = ""
    priority: str = Field("P2", description="P0/P1/P2/P3")


class CaseUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    method: str | None = None
    url: str | None = Field(None, min_length=1, max_length=500)
    headers: str | None = None
    body: str | None = None
    expected_status: int | None = None
    expected_body: str | None = None
    priority: str | None = None


class CaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    description: str
    method: str
    url: str
    headers: str
    body: str
    expected_status: int
    expected_body: str
    priority: str
    created_at: datetime
    updated_at: datetime
