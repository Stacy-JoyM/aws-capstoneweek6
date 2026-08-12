"""SQLAlchemy models and DB helpers."""

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from config import get_settings


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[float] = mapped_column(Float)
    stock: Mapped[int] = mapped_column(Integer, default=0)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(Integer, index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


settings = get_settings()
engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    if not settings.seed_demo_data:
        return
    with SessionLocal() as session:
        existing = session.scalar(select(Product).limit(1))
        if existing:
            return
        session.add_all(
            [
                Product(
                    sku="SKU-TEE-001",
                    name="Classic Tee",
                    description="Soft cotton tee for everyday wear.",
                    price=24.99,
                    stock=100,
                ),
                Product(
                    sku="SKU-HOOD-001",
                    name="Studio Hoodie",
                    description="Midweight hoodie with kangaroo pocket.",
                    price=59.00,
                    stock=50,
                ),
                Product(
                    sku="SKU-CAP-001",
                    name="Trail Cap",
                    description="Adjustable cap for sunny days.",
                    price=18.50,
                    stock=75,
                ),
            ]
        )
        session.commit()


def get_session() -> Session:
    return SessionLocal()
