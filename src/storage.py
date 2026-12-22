import os
import ssl
from datetime import datetime, timezone

import certifi
from sqlalchemy import DateTime, Float, ForeignKey, Integer, LargeBinary, String, UniqueConstraint, create_engine, select, update
from sqlalchemy.dialects.mysql import MEDIUMBLOB
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "monitor_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class Event(Base):
    __tablename__ = "monitor_events"
    __table_args__ = (UniqueConstraint("run_id", "track_id", "rule", name="uq_monitor_event_rule"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("monitor_runs.id"), index=True)
    track_id: Mapped[int] = mapped_column(Integer)
    rule: Mapped[str] = mapped_column(String(24))
    seconds: Mapped[float] = mapped_column(Float)
    speed_kmh: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    evidence: Mapped[bytes] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), "mysql"))


class Store:
    def __init__(self, data_dir):
        configured_url = os.environ.get("DATABASE_URL")
        if configured_url:
            url = make_url(configured_url)
            if url.drivername != "mysql+pymysql" or url.query:
                raise ValueError("DATABASE_URL must use mysql+pymysql with credentials and no query parameters")
            tls = ssl.create_default_context(cafile=os.getenv("DATABASE_CA_FILE", certifi.where()))
            self.engine = create_engine(url, pool_pre_ping=True, pool_recycle=240, connect_args={"ssl": tls})
        else:
            self.engine = create_engine(f"sqlite:///{(data_dir / 'monitor.sqlite3').as_posix()}", poolclass=NullPool)

        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db, db.begin():
            db.execute(update(Run).where(Run.status.in_(("ready", "running"))).values(status="interrupted"))

    def create_run(self, session_id, source, kind):
        with Session(self.engine) as db, db.begin():
            db.add(Run(id=session_id, source=source, kind=kind, status="ready"))

    def set_status(self, run_id, status):
        with Session(self.engine) as db, db.begin():
            db.execute(update(Run).where(Run.id == run_id).values(status=status))

    def record(self, run_id, events, evidence):
        with Session(self.engine) as db, db.begin():
            db.add_all(Event(run_id=run_id, track_id=event.track_id, rule=event.rule,
                             seconds=round(event.seconds, 2), speed_kmh=event.speed_kmh,
                             evidence=evidence) for event in events)

    def runs(self):
        with Session(self.engine) as db:
            runs = db.scalars(select(Run).order_by(Run.created_at.desc(), Run.id.desc()).limit(50))
            return [{"id": run.id, "source": run.source, "kind": run.kind, "status": run.status,
                     "created_at": run.created_at.isoformat() + "Z"} for run in runs]

    def events(self, run_id, before):
        with Session(self.engine) as db:
            query = select(Event.id, Event.track_id, Event.rule, Event.seconds, Event.speed_kmh,
                           Event.created_at).where(Event.run_id == run_id)
            if before is not None:
                query = query.where(Event.id < before)
            rows = db.execute(query.order_by(Event.id.desc()).limit(101)).all()
            return {
                "events": [{"id": row.id, "track_id": row.track_id, "rule": row.rule,
                            "seconds": row.seconds, "speed_kmh": row.speed_kmh,
                            "created_at": row.created_at.isoformat() + "Z"} for row in rows[:100]],
                "next_before": rows[99].id if len(rows) > 100 else None,
            }

    def evidence(self, event_id):
        with Session(self.engine) as db:
            return db.scalar(select(Event.evidence).where(Event.id == event_id))
