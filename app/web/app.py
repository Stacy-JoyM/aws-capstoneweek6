"""FastAPI storefront: products (cached) + orders enqueued to SQS."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import boto3
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cache import cache_delete, cache_get, cache_set
from config import get_settings
from db import Order, Product, get_session, init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()

PRODUCTS_CACHE_KEY = "products:all"


class OrderCreate(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1, le=100)


class OrderOut(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str


def get_db():
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def get_sqs():
    if not settings.use_sqs or not settings.sqs_queue_url:
        return None
    kwargs = {"region_name": settings.aws_region}
    if settings.aws_endpoint_url:
        kwargs["endpoint_url"] = settings.aws_endpoint_url
    return boto3.client("sqs", **kwargs)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "web", "environment": settings.environment}


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="utf-8" />
      <title>Resilient Shop</title>
      <style>
        body { font-family: Georgia, serif; max-width: 720px; margin: 3rem auto; padding: 0 1rem;
               background: linear-gradient(#f7f3ec, #ebe4d8); min-height: 100vh; color: #1c1917; }
        h1 { font-size: 2.4rem; margin-bottom: 0.25rem; }
        p { color: #44403c; }
        a { color: #0f766e; }
        code { background: #e7e5e4; padding: 0.1rem 0.35rem; }
      </style>
    </head>
    <body>
      <h1>Resilient Shop</h1>
      <p>Mission-critical demo storefront on ECS Fargate (Multi-AZ).</p>
      <ul>
        <li><a href="/products">GET /products</a> — catalog (ElastiCache)</li>
        <li><a href="/docs">OpenAPI docs</a> — place orders (SQS)</li>
        <li><a href="/health">GET /health</a> — ALB health check</li>
      </ul>
    </body>
    </html>
    """


@app.get("/products")
def list_products(db: Session = Depends(get_db)) -> dict[str, Any]:
    cached = cache_get(PRODUCTS_CACHE_KEY)
    if cached is not None:
        return {"source": "cache", "products": cached}

    rows = db.scalars(select(Product).order_by(Product.id)).all()
    products = [
        {
            "id": p.id,
            "sku": p.sku,
            "name": p.name,
            "description": p.description,
            "price": p.price,
            "stock": p.stock,
        }
        for p in rows
    ]
    cache_set(PRODUCTS_CACHE_KEY, products)
    return {"source": "database", "products": products}


@app.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    cache_key = f"products:{product_id}"
    cached = cache_get(cache_key)
    if cached is not None:
        return {"source": "cache", "product": cached}

    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    payload = {
        "id": product.id,
        "sku": product.sku,
        "name": product.name,
        "description": product.description,
        "price": product.price,
        "stock": product.stock,
    }
    cache_set(cache_key, payload)
    return {"source": "database", "product": payload}


@app.post("/orders", response_model=OrderOut)
def create_order(
    body: OrderCreate,
    db: Session = Depends(get_db),
) -> Order:
    product = db.get(Product, body.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if product.stock < body.quantity:
        raise HTTPException(status_code=400, detail="Insufficient stock")

    order = Order(product_id=product.id, quantity=body.quantity, status="PENDING")
    db.add(order)
    db.commit()
    db.refresh(order)

    message = {
        "order_id": order.id,
        "product_id": product.id,
        "quantity": body.quantity,
    }
    sqs = get_sqs()
    if sqs and settings.sqs_queue_url:
        sqs.send_message(
            QueueUrl=settings.sqs_queue_url,
            MessageBody=json.dumps(message),
        )
        logger.info("Enqueued order %s to SQS", order.id)
    else:
        logger.info("SQS disabled; order %s left PENDING for local/dev", order.id)

    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.post("/admin/cache/clear")
def clear_product_cache() -> dict[str, str]:
    cache_delete(PRODUCTS_CACHE_KEY)
    return {"status": "cleared", "key": PRODUCTS_CACHE_KEY}
