"""Tables du service comptable (base dédiée, préfixe acc_). Aucune clé étrangère vers l'opérationnel :
la comptabilité ne connaît les opérations qu'au travers des événements reçus (readme_cons §5)."""
from decimal import Decimal

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from ..utils import new_id, utcnow

MONEY = Numeric(16, 2)


class AccBase(DeclarativeBase):
    pass


class Entry(AccBase):
    """Écriture du journal : chaînée (hash) et équilibrée. Jamais modifiée ni supprimée."""
    __tablename__ = "acc_entries"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    event_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)  # idempotence
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    label: Mapped[str] = mapped_column(String(200))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    dims: Mapped[dict] = mapped_column(JSON, default=dict)
    reverses_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor: Mapped[str] = mapped_column(String(64), default="system")
    justification: Mapped[str] = mapped_column(Text, default="")
    occurred_at = mapped_column(DateTime, nullable=False)
    created_at = mapped_column(DateTime, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    lines = relationship("Line", order_by="Line.id", lazy="selectin")


class Line(AccBase):
    """Ligne débit/crédit. Les dimensions d'analyse sont génériques ; chaque projet leur donne un sens
    dans accounting/chart.py (ex. scope = projet client, party = contributeur, item = modèle)."""
    __tablename__ = "acc_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_seq: Mapped[int] = mapped_column(Integer, ForeignKey("acc_entries.seq"), index=True)
    account: Mapped[str] = mapped_column(String(8), index=True)
    debit: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    occurred_at = mapped_column(DateTime, nullable=False, index=True)
    scope_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    party_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    item_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    category: Mapped[str | None] = mapped_column(String(24), index=True, nullable=True)


class ProcessedEvent(AccBase):
    """Événements déjà traités (idempotence du consommateur) et position de lecture."""
    __tablename__ = "acc_processed_events"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_seq: Mapped[int] = mapped_column(Integer, index=True)
    event_type: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(10))  # posted | ignored | error
    entry_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(255), default="")
    processed_at = mapped_column(DateTime, default=utcnow)


class Cursor(AccBase):
    __tablename__ = "acc_cursor"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    updated_at = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Closure(AccBase):
    """Clôture journalière signée (HMAC) : soldes, contrôle de la chaîne, nombre d'écritures."""
    __tablename__ = "acc_daily_closures"
    day = mapped_column(Date, primary_key=True)
    opening: Mapped[dict] = mapped_column(JSON)
    movements: Mapped[dict] = mapped_column(JSON)
    closing: Mapped[dict] = mapped_column(JSON)
    declared: Mapped[dict] = mapped_column(JSON, default=dict)  # soldes de caisse déclarés (contrôle)
    entries_count: Mapped[int] = mapped_column(Integer)
    last_seq: Mapped[int] = mapped_column(Integer)
    chain_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10))  # ok | anomaly
    signature: Mapped[str] = mapped_column(String(64))
    created_at = mapped_column(DateTime, default=utcnow)


class CashDeclaration(AccBase):
    """Solde de caisse/trésorerie déclaré par un responsable pour une journée (contrôlé à la clôture)."""
    __tablename__ = "acc_cash_declarations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("dec_"))
    day = mapped_column(Date, index=True)
    account: Mapped[str] = mapped_column(String(8))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    actor: Mapped[str] = mapped_column(String(64))
    created_at = mapped_column(DateTime, default=utcnow)


class Anomaly(AccBase):
    __tablename__ = "acc_anomalies"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("ano_"))
    kind: Mapped[str] = mapped_column(String(24))
    description: Mapped[str] = mapped_column(String(255))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | justified | corrected
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str] = mapped_column(String(64), default="")
    resolved_at = mapped_column(DateTime, nullable=True)
    created_at = mapped_column(DateTime, default=utcnow)
