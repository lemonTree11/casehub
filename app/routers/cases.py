"""用例相关接口：/api/cases"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Case, Project
from ..schemas import CaseCreate, CaseOut, CaseUpdate

router = APIRouter(prefix="/api/cases", tags=["用例"])


@router.get("", response_model=list[CaseOut], summary="用例列表")
def list_cases(
    project_id: int | None = Query(None, description="按项目筛选"),
    priority: str | None = Query(None, description="按优先级筛选"),
    keyword: str | None = Query(None, description="按标题模糊搜索"),
    db: Session = Depends(get_db),
):
    stmt = select(Case)
    if project_id is not None:
        stmt = stmt.where(Case.project_id == project_id)
    if priority:
        stmt = stmt.where(Case.priority == priority.upper())
    if keyword:
        stmt = stmt.where(Case.title.ilike(f"%{keyword}%"))
    return db.scalars(stmt.order_by(Case.id.desc())).all()


@router.post("", response_model=CaseOut, status_code=201, summary="新建用例")
def create_case(payload: CaseCreate, db: Session = Depends(get_db)):
    if not db.get(Project, payload.project_id):
        raise HTTPException(status_code=400, detail="所属项目不存在")
    case = Case(**payload.model_dump())
    db.add(case)
    db.commit()
    db.refresh(case)
    return case


@router.get("/{case_id}", response_model=CaseOut, summary="用例详情")
def get_case(case_id: int, db: Session = Depends(get_db)):
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    return case


@router.patch("/{case_id}", response_model=CaseOut, summary="更新用例")
def update_case(case_id: int, payload: CaseUpdate, db: Session = Depends(get_db)):
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(case, field, value)
    db.commit()
    db.refresh(case)
    return case


@router.delete("/{case_id}", status_code=204, summary="删除用例")
def delete_case(case_id: int, db: Session = Depends(get_db)):
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    db.delete(case)
    db.commit()
