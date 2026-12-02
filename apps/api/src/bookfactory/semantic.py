"""Author-declared world events, independent story and reading clocks, and POV memory."""
import hashlib
import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import ForeignKey, Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import PlanningDocument, project, scene, uid

router=APIRouter(prefix="/projects/{project_id}",tags=["Мир"])
Layer=Literal["reality","dream","memory","plan"]
EntityKind=Literal["character","place","item","secret","thread","rule","organization","other"]
Predicate=Literal["status","health","location","owner","holder","lost","holds_clue","knows","inferred","revealed","belief","opened","resolved","exception","ability"]

class Entity(Base):
    __tablename__="world_entities"
    id:Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    project_id:Mapped[str]=mapped_column(ForeignKey("literature_projects.id"),index=True)
    name:Mapped[str]=mapped_column(String(300))
    kind:Mapped[str]=mapped_column(String(32))
    description:Mapped[str]=mapped_column(Text,default="")

class WorldEvent(Base):
    __tablename__="world_events"
    id:Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    project_id:Mapped[str]=mapped_column(ForeignKey("literature_projects.id"),index=True)
    entity_id:Mapped[str]=mapped_column(ForeignKey("world_entities.id"),index=True)
    predicate:Mapped[str]=mapped_column(String(40))
    value:Mapped[str]=mapped_column(Text)
    at:Mapped[int|None]=mapped_column(Integer,index=True)
    reading_order:Mapped[int|None]=mapped_column(Integer)
    layer:Mapped[str]=mapped_column(String(24))
    holder_id:Mapped[str|None]=mapped_column(ForeignKey("world_entities.id"))
    source:Mapped[str]=mapped_column(Text)
    basis_id:Mapped[str|None]=mapped_column(ForeignKey("world_events.id"))

class SceneScope(Base):
    __tablename__="world_scene_scopes"
    scene_id:Mapped[str]=mapped_column(ForeignKey("literature_scenes.id"),primary_key=True)
    project_id:Mapped[str]=mapped_column(ForeignKey("literature_projects.id"),index=True)
    at:Mapped[int|None]=mapped_column(Integer)
    reading_order:Mapped[int|None]=mapped_column(Integer)
    layer:Mapped[str]=mapped_column(String(24))
    plan_id:Mapped[str|None]=mapped_column(ForeignKey("literature_planning_documents.id"))
    pov_id:Mapped[str|None]=mapped_column(ForeignKey("world_entities.id"))

class EntityBody(BaseModel):
    name:str=Field(min_length=1,max_length=300)
    kind:EntityKind
    description:str=Field(default="",max_length=8000)

class WorldBody(BaseModel):
    entity_id:str
    predicate:Predicate
    value:str=Field(min_length=1,max_length=2000)
    at:int|None=None
    reading_order:int|None=None
    layer:Layer="reality"
    holder_id:str|None=None
    source:str=Field(min_length=1,max_length=8000)
    basis_id:str|None=None

class ScopeBody(BaseModel):
    plan_id:str|None=None
    at:int|None=None
    reading_order:int|None=None
    layer:Layer="reality"
    pov_id:str|None=None

def record(obj):
    return {col.name:getattr(obj,col.name) for col in obj.__table__.columns}

def scoped_entity(db,project_id,id,kind=None):
    e=db.get(Entity,id)
    if not e or e.project_id!=project_id:
        raise HTTPException(404,"Сущность отсутствует в этом мире")
    if kind and e.kind!=kind:
        raise HTTPException(422,"Требуется персонаж этого мира")
    return e

@router.get("/entities")
def entities(project_id:str,db:Session=Depends(get_db)):
    project(db,project_id)
    return [record(e) for e in db.scalars(select(Entity).where(Entity.project_id==project_id).order_by(Entity.name,Entity.id))]

@router.post("/entities",status_code=201)
def add_entity(project_id:str,body:EntityBody,db:Session=Depends(get_db)):
    project(db,project_id,True)
    e=Entity(project_id=project_id,**body.model_dump())
    db.add(e)
    db.commit()
    return record(e)

@router.get("/timeline")
def timeline(project_id:str,db:Session=Depends(get_db)):
    project(db,project_id)
    return [record(e) for e in db.scalars(select(WorldEvent).where(WorldEvent.project_id==project_id).order_by(WorldEvent.at.nulls_last(),WorldEvent.id))]

@router.post("/timeline",status_code=201)
def add_event(project_id:str,body:WorldBody,db:Session=Depends(get_db)):
    project(db,project_id,True)
    scoped_entity(db,project_id,body.entity_id)
    if body.holder_id:
        scoped_entity(db,project_id,body.holder_id,"character")
    if body.predicate in {"knows","inferred","holds_clue","belief"} and not body.holder_id:
        raise HTTPException(422,"Укажите носителя знания или убеждения")
    if body.predicate=="revealed" and body.reading_order is None:
        raise HTTPException(422,"Укажите момент раскрытия читателю")
    if body.predicate=="inferred" and not body.basis_id:
        raise HTTPException(422,"Для вывода нужна зарегистрированная улика")
    if body.basis_id:
        basis=db.get(WorldEvent,body.basis_id)
        if not basis or basis.project_id!=project_id:
            raise HTTPException(422,"Основание отсутствует в этом мире")
        if body.predicate=="inferred" and (basis.holder_id!=body.holder_id or basis.predicate not in {"holds_clue","knows","inferred"} or basis.layer!="reality" or basis.at is None or body.at is None or basis.at>body.at):
            raise HTTPException(422,"Персонаж не имел этого основания в указанный момент")
    event=WorldEvent(project_id=project_id,**body.model_dump())
    db.add(event)
    db.commit()
    return record(event)

def project_state(events,at,layer,reading_order):
    latest={}
    uncertain=[]
    for e in events:
        if e.layer!=layer:
            continue
        if e.predicate=="revealed":
            if reading_order is None or e.reading_order is None or e.reading_order>reading_order:
                continue
            clock=e.reading_order
        else:
            if at is None or e.at is None:
                uncertain.append(record(e))
                continue
            if e.at>at:
                continue
            clock=e.at
        field="holder" if e.predicate=="lost" else ("knows" if e.predicate=="inferred" else e.predicate)
        key=(e.entity_id,field,e.holder_id)
        prev=latest.get(key)
        if not prev or clock>prev[0]:
            latest[key]=(clock,[e])
        elif clock==prev[0]:
            prev[1].append(e)
    items=[]
    for _,records in latest.values():
        values={(e.predicate,e.value) for e in records}
        if len(values)>1:
            uncertain.extend(record(e) for e in records)
        else:
            items.append(record(sorted(records,key=lambda e:e.id)[0]))
    return {"items":sorted(items,key=lambda e:e["id"]),"uncertain":sorted(uncertain,key=lambda e:e["id"])}

@router.get("/world-state")
def world_state(project_id:str,at:int|None=None,layer:Layer="reality",reading_order:int|None=None,db:Session=Depends(get_db)):
    project(db,project_id)
    rows=db.scalars(select(WorldEvent).where(WorldEvent.project_id==project_id)).all()
    return project_state(rows,at,layer,reading_order)

@router.get("/scenes/{scene_id}/scope")
def scope(project_id:str,scene_id:str,db:Session=Depends(get_db)):
    scene(db,project_id,scene_id)
    row=db.get(SceneScope,scene_id)
    return record(row) if row else ScopeBody().model_dump()

@router.put("/scenes/{scene_id}/scope")
def set_scope(project_id:str,scene_id:str,body:ScopeBody,db:Session=Depends(get_db)):
    project(db,project_id,True)
    scene(db,project_id,scene_id)
    if body.plan_id:
        plan=db.get(PlanningDocument,body.plan_id)
        if not plan or plan.project_id!=project_id or plan.kind!="plan" or plan.approved_at is None:
            raise HTTPException(422,"Укажите утверждённый план из этого проекта")
    if body.pov_id:
        scoped_entity(db,project_id,body.pov_id,"character")
    row=db.get(SceneScope,scene_id) or SceneScope(project_id=project_id,scene_id=scene_id)
    for k,v in body.model_dump().items():
        setattr(row,k,v)
    db.add(row)
    db.commit()
    return record(row)

def scene_memory(db,project_id,scene_id):
    frame=db.get(SceneScope,scene_id)
    rows=db.scalars(select(WorldEvent).where(WorldEvent.project_id==project_id)).all()
    entity_rows=db.scalars(select(Entity).where(Entity.project_id==project_id)).all()
    # Bind validation to concealed as well as visible source data without
    # disclosing private canon to the writer's context.
    source={"entities": sorted((record(e) for e in entity_rows),key=lambda e:e["id"]),
            "events": sorted((record(e) for e in rows),key=lambda e:e["id"])}
    source_hash=hashlib.sha256(json.dumps(source,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode("utf-8")).hexdigest()
    if not frame:
        return {"frame":None,"states":[],"source_hash":source_hash}
    states=project_state(rows,frame.at,frame.layer,frame.reading_order)
    # Concealed information about a secret does not enter the writer context through author notes.
    visible=[e for e in states["items"] if e["predicate"]!="revealed" and
             (e["predicate"] not in {"knows","holds_clue","inferred","belief"} or e["holder_id"]==frame.pov_id)]
    entities={e.id:e for e in entity_rows}
    visible=[e for e in visible if entities[e["entity_id"]].kind!="secret" or
             (frame.pov_id and e["holder_id"]==frame.pov_id)]
    return {"frame":record(frame),"source_hash":source_hash,"states":[{"id":e["id"],"entity":entities[e["entity_id"]].name,
            "predicate":e["predicate"],"value":e["value"],"at":e["at"]} for e in visible]}

