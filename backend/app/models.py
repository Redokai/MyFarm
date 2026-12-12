from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Column
from sqlmodel import Field, Session, SQLModel, create_engine, select

from .config import settings
from .pricing import Rates


def now() -> datetime:
    return datetime.now(timezone.utc)


class Job(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12], primary_key=True)
    created_at: datetime = Field(default_factory=now)
    kind: str = "ai"  # "ai" (imagem) ou "stl" (STL enviado)
    status: str = "queued"  # queued | running | done | error
    progress: float = 0.0
    message: str = ""
    customer: str = ""
    notes: str = ""
    image_name: str = ""
    params: dict = Field(default_factory=dict, sa_column=Column(JSON))
    variants: list = Field(default_factory=list, sa_column=Column(JSON))
    selected: int = 0
    gen_seconds: float = 0.0
    peak_vram_gb: float = 0.0
    error: str = ""


class Material(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    orca_filament: str = ""  # nome do perfil de filamento no OrcaSlicer
    cost_per_kg: float = 120.0
    density: float = 1.24
    active: bool = True


class QuoteRecord(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    job_id: str = Field(index=True)
    created_at: datetime = Field(default_factory=now)
    variant: int = 0
    inputs: dict = Field(default_factory=dict, sa_column=Column(JSON))
    slice: dict = Field(default_factory=dict, sa_column=Column(JSON))
    result: dict = Field(default_factory=dict, sa_column=Column(JSON))


class AppSetting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: dict = Field(default_factory=dict, sa_column=Column(JSON))


engine = create_engine(settings.db_url, connect_args={"check_same_thread": False})


def init_db() -> None:
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        if not s.get(AppSetting, "rates"):
            s.add(AppSetting(key="rates", value=Rates().__dict__))
        if not s.get(AppSetting, "slicer"):
            s.add(AppSetting(key="slicer", value={"machine": "", "process": "", "infill_pct": 15, "supports": True}))
        if not s.exec(select(Material)).first():
            s.add(Material(name="PLA", orca_filament="", cost_per_kg=120, density=1.24))
            s.add(Material(name="PETG", orca_filament="", cost_per_kg=130, density=1.27))
        s.commit()


def get_setting(key: str) -> dict:
    with Session(engine) as s:
        row = s.get(AppSetting, key)
        return dict(row.value) if row else {}


def set_setting(key: str, value: dict) -> None:
    with Session(engine) as s:
        row = s.get(AppSetting, key) or AppSetting(key=key)
        row.value = value
        s.add(row)
        s.commit()
