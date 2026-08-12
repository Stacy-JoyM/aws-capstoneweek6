"""
SQS worker: polls order messages and marks orders PROCESSED in RDS.

Designed to run as an ECS Fargate service that scales on SQS queue depth.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime

import boto3
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import DateTime, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("worker")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg2://shop:shop@localhost:5432/shop"
    aws_region: str = "us-east-1"
    aws_endpoint_url: str | None = None
    sqs_queue_url: str = ""
    poll_wait_seconds: int = 20
    visibility_timeout: int = 60
    processing_delay_seconds: float = 1.0


settings = Settings()


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def process_order(order_id: int) -> None:
    with SessionLocal() as session:
        order = session.get(Order, order_id)
        if not order:
            logger.warning("Order %s not found", order_id)
            return
        if order.status == "PROCESSED":
            logger.info("Order %s already processed", order_id)
            return
        time.sleep(settings.processing_delay_seconds)
        order.status = "PROCESSED"
        order.updated_at = datetime.utcnow()
        session.commit()
        logger.info("Processed order %s", order_id)


def poll_forever() -> None:
    if not settings.sqs_queue_url:
        raise SystemExit("SQS_QUEUE_URL is required for the worker")

    sqs_kwargs = {"region_name": settings.aws_region}
    if settings.aws_endpoint_url:
        sqs_kwargs["endpoint_url"] = settings.aws_endpoint_url
    sqs = boto3.client("sqs", **sqs_kwargs)
    logger.info("Worker started; polling %s", settings.sqs_queue_url)

    while True:
        response = sqs.receive_message(
            QueueUrl=settings.sqs_queue_url,
            MaxNumberOfMessages=5,
            WaitTimeSeconds=settings.poll_wait_seconds,
            VisibilityTimeout=settings.visibility_timeout,
        )
        messages = response.get("Messages", [])
        if not messages:
            continue

        for message in messages:
            receipt = message["ReceiptHandle"]
            try:
                body = json.loads(message["Body"])
                order_id = int(body["order_id"])
                process_order(order_id)
                sqs.delete_message(QueueUrl=settings.sqs_queue_url, ReceiptHandle=receipt)
            except Exception:
                logger.exception("Failed to process message: %s", message.get("Body"))
                # Leave message for retry / DLQ after visibility timeout


if __name__ == "__main__":
    # Allow ECS task definition to inject env vars with either case style.
    if not settings.sqs_queue_url and os.getenv("SQS_QUEUE_URL"):
        settings.sqs_queue_url = os.environ["SQS_QUEUE_URL"]
    poll_forever()
