from datetime import datetime

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class ProbeShift(Base):
    """One bench shift of supplemental probes for a calculation.

    `claimed` counts points already taken from the shift quota; reporting never releases a slot.
    """

    __tablename__ = "probe_shifts"
    __table_args__ = (UniqueConstraint("run_id", name="one_probe_shift_per_run"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    slots: Mapped[int] = mapped_column(Integer)
    claimed: Mapped[int] = mapped_column(Integer, default=0)
    actor: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class ProbeMeasurement(Base):
    """A claimed probe. Its reading joins the training set once, when reported.

    (shift, sample, tension) is unique, so a repeated report cannot count the reading twice.
    """

    __tablename__ = "probe_measurements"
    __table_args__ = (UniqueConstraint("shift_id", "sample_id", "tension_n", name="one_probe_per_shift"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    shift_id: Mapped[str] = mapped_column(ForeignKey("probe_shifts.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    sample_id: Mapped[str] = mapped_column(String(120))
    tension_n: Mapped[float] = mapped_column(Float)
    planned_helps: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="claimed")
    claimed_by: Mapped[str] = mapped_column(String(160))
    claimed_at: Mapped[datetime] = mapped_column(default=utcnow)
    measured_drop_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    reported_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    reported_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
