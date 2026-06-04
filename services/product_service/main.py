"""
services/product_service/main.py
=================================
Handles:
  - Product CRUD (seller creates, admin approves)
  - Category management
  - Inventory tracking
  - Full-text search (PostgreSQL)
  - Redis caching for product listings
  - Pagination
"""

from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session
from pydantic import BaseModel
from jose import jwt, JWTError
from fastapi.security import OAuth2PasswordBearer
from typing import Optional, List
import redis
import json
import os

# ─── App Setup ────────────────────────────────────────────────
app = FastAPI(title="Product Service", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ucpuser:ucppassword@localhost:5432/ucpdb")
REDIS_URL    = os.getenv("REDIS_URL", "redis://localhost:6379")
SECRET_KEY   = os.getenv("SECRET_KEY", "dev-secret-key")
ALGORITHM    = "HS256"

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
redis_client = redis.from_url(REDIS_URL, decode_responses=True)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(token: str = Depends(oauth2_scheme)) -> Optional[dict]:
    """Decode JWT. Returns None if no token (public endpoints)."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return {"id": int(payload["sub"]), "role": payload.get("role", "customer")}
    except JWTError:
        return None


def require_auth(user: dict = Depends(get_current_user)):
    if not user:
        raise HTTPException(401, "Authentication required")
    return user


def require_seller(user: dict = Depends(require_auth)):
    if user["role"] not in ("seller", "admin"):
        raise HTTPException(403, "Seller or Admin access required")
    return user


# ─── Schemas ──────────────────────────────────────────────────
class ProductCreate(BaseModel):
    name: str
    description: Optional[str] = None
    price: float
    mrp: Optional[float] = None
    brand: Optional[str] = None
    sku: Optional[str] = None
    category_id: int
    initial_stock: Optional[int] = 0

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    price: Optional[float] = None
    brand: Optional[str] = None
    is_active: Optional[bool] = None

class InventoryUpdate(BaseModel):
    quantity: int      # add this many units
    warehouse: Optional[str] = "Main"

class CategoryCreate(BaseModel):
    name: str
    slug: str
    parent_id: Optional[int] = None


# ─── CATEGORY ENDPOINTS ───────────────────────────────────────
@app.get("/categories")
def get_categories(db: Session = Depends(get_db)):
    cached = redis_client.get("categories:all")
    if cached:
        return json.loads(cached)

    rows = db.execute(text("SELECT * FROM categories ORDER BY name")).fetchall()
    result = [dict(r._mapping) for r in rows]
    redis_client.setex("categories:all", 3600, json.dumps(result))  # cache 1 hour
    return result


@app.post("/categories", status_code=201)
def create_category(data: CategoryCreate, user: dict = Depends(require_auth), db: Session = Depends(get_db)):
    if user["role"] != "admin":
        raise HTTPException(403, "Admin only")
    result = db.execute(
        text("INSERT INTO categories (name, slug, parent_id) VALUES (:name, :slug, :parent_id) RETURNING *"),
        data.dict()
    )
    db.commit()
    redis_client.delete("categories:all")
    return dict(result.fetchone()._mapping)


# ─── PRODUCT ENDPOINTS ────────────────────────────────────────
@app.get("/products")
def list_products(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    category_id: Optional[int] = None,
    brand: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    sort: str = Query("created_at", regex="^(price|rating|created_at)$"),
    order: str = Query("desc", regex="^(asc|desc)$"),
    db: Session = Depends(get_db)
):
    """List products with filters and pagination. Results cached in Redis."""
    cache_key = f"products:list:{page}:{limit}:{category_id}:{brand}:{min_price}:{max_price}:{sort}:{order}"
    cached = redis_client.get(cache_key)
    if cached:
        return json.loads(cached)

    conditions = ["p.is_active = TRUE"]
    params = {"limit": limit, "offset": (page - 1) * limit}

    if category_id:
        conditions.append("p.category_id = :cat_id")
        params["cat_id"] = category_id
    if brand:
        conditions.append("p.brand ILIKE :brand")
        params["brand"] = f"%{brand}%"
    if min_price is not None:
        conditions.append("p.price >= :min_price")
        params["min_price"] = min_price
    if max_price is not None:
        conditions.append("p.price <= :max_price")
        params["max_price"] = max_price

    where_clause = " AND ".join(conditions)
    query = f"""
        SELECT p.*, c.name AS category_name, inv.quantity AS stock
        FROM products p
        LEFT JOIN categories c ON p.category_id = c.id
        LEFT JOIN inventory inv ON inv.product_id = p.id
        WHERE {where_clause}
        ORDER BY p.{sort} {order}
        LIMIT :limit OFFSET :offset
    """

    rows = db.execute(text(query), params).fetchall()
    count = db.execute(text(f"SELECT COUNT(*) FROM products p WHERE {where_clause}"), params).scalar()

    result = {
        "total": count,
        "page": page,
        "limit": limit,
        "products": [dict(r._mapping) for r in rows]
    }
    redis_client.setex(cache_key, 120, json.dumps(result, default=str))  # cache 2 min
    return result


@app.get("/products/search")
def search_products(
    q: str = Query(..., min_length=2),
    page: int = 1,
    limit: int = 20,
    db: Session = Depends(get_db)
):
    """Full-text search using PostgreSQL GIN index."""
    offset = (page - 1) * limit
    rows = db.execute(
        text("""
            SELECT p.*, c.name AS category_name, inv.quantity AS stock,
                   ts_rank(to_tsvector('english', p.name), plainto_tsquery(:q)) AS rank
            FROM products p
            LEFT JOIN categories c ON p.category_id = c.id
            LEFT JOIN inventory inv ON inv.product_id = p.id
            WHERE to_tsvector('english', p.name || ' ' || COALESCE(p.description,''))
                  @@ plainto_tsquery(:q)
            AND p.is_active = TRUE
            ORDER BY rank DESC
            LIMIT :limit OFFSET :offset
        """),
        {"q": q, "limit": limit, "offset": offset}
    ).fetchall()
    return {"query": q, "results": [dict(r._mapping) for r in rows]}


@app.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db)):
    """Get single product. Cached per product ID."""
    cached = redis_client.get(f"product:{product_id}")
    if cached:
        return json.loads(cached)

    row = db.execute(
        text("""
            SELECT p.*, c.name AS category_name, inv.quantity AS stock,
                   inv.reserved AS reserved_stock
            FROM products p
            LEFT JOIN categories c ON p.category_id = c.id
            LEFT JOIN inventory inv ON inv.product_id = p.id
            WHERE p.id = :id
        """),
        {"id": product_id}
    ).fetchone()

    if not row:
        raise HTTPException(404, "Product not found")

    result = dict(row._mapping)
    redis_client.setex(f"product:{product_id}", 300, json.dumps(result, default=str))
    return result


@app.post("/products", status_code=201)
def create_product(data: ProductCreate, user: dict = Depends(require_seller), db: Session = Depends(get_db)):
    """Seller creates a product + auto-creates inventory row."""
    import re
    slug = re.sub(r'[^a-z0-9]+', '-', data.name.lower()).strip('-')
    # Make slug unique
    existing = db.execute(text("SELECT id FROM products WHERE slug LIKE :s"), {"s": f"{slug}%"}).fetchall()
    if existing:
        slug = f"{slug}-{len(existing)}"

    result = db.execute(
        text("""
            INSERT INTO products (seller_id, category_id, name, slug, description, price, mrp, brand, sku)
            VALUES (:seller_id, :category_id, :name, :slug, :description, :price, :mrp, :brand, :sku)
            RETURNING *
        """),
        {**data.dict(exclude={"initial_stock"}), "seller_id": user["id"], "slug": slug}
    )
    product = dict(result.fetchone()._mapping)

    # Create inventory row
    db.execute(
        text("INSERT INTO inventory (product_id, quantity) VALUES (:pid, :qty)"),
        {"pid": product["id"], "qty": data.initial_stock or 0}
    )
    db.commit()

    # Clear listing caches
    for key in redis_client.scan_iter("products:list:*"):
        redis_client.delete(key)

    return product


@app.put("/products/{product_id}")
def update_product(
    product_id: int,
    data: ProductUpdate,
    user: dict = Depends(require_seller),
    db: Session = Depends(get_db)
):
    product = db.execute(text("SELECT * FROM products WHERE id=:id"), {"id": product_id}).fetchone()
    if not product:
        raise HTTPException(404, "Product not found")
    if product.seller_id != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "Not your product")

    updates = {k: v for k, v in data.dict().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update")

    set_clause = ", ".join(f"{k}=:{k}" for k in updates)
    updates["id"] = product_id
    db.execute(text(f"UPDATE products SET {set_clause} WHERE id=:id"), updates)
    db.commit()

    redis_client.delete(f"product:{product_id}")
    for key in redis_client.scan_iter("products:list:*"):
        redis_client.delete(key)

    return {"message": "Product updated"}


# ─── INVENTORY ENDPOINTS ──────────────────────────────────────
@app.get("/inventory/{product_id}")
def get_inventory(product_id: int, db: Session = Depends(get_db)):
    row = db.execute(
        text("SELECT * FROM inventory WHERE product_id=:pid"), {"pid": product_id}
    ).fetchone()
    if not row:
        raise HTTPException(404, "Inventory not found")
    return dict(row._mapping)


@app.post("/inventory/{product_id}/restock")
def restock(
    product_id: int,
    data: InventoryUpdate,
    user: dict = Depends(require_seller),
    db: Session = Depends(get_db)
):
    """Add stock to a product."""
    db.execute(
        text("UPDATE inventory SET quantity = quantity + :qty WHERE product_id=:pid"),
        {"qty": data.quantity, "pid": product_id}
    )
    db.commit()
    redis_client.delete(f"product:{product_id}")
    return {"message": f"Added {data.quantity} units"}


# ─── REVIEWS ──────────────────────────────────────────────────
@app.get("/products/{product_id}/reviews")
def get_reviews(product_id: int, db: Session = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT r.*, u.username FROM reviews r
            JOIN users u ON u.id = r.user_id
            WHERE r.product_id=:pid ORDER BY r.created_at DESC
        """),
        {"pid": product_id}
    ).fetchall()
    return [dict(r._mapping) for r in rows]


@app.post("/products/{product_id}/reviews", status_code=201)
def add_review(
    product_id: int,
    data: dict,
    user: dict = Depends(require_auth),
    db: Session = Depends(get_db)
):
    rating = data.get("rating")
    if not rating or rating not in range(1, 6):
        raise HTTPException(400, "Rating must be 1-5")

    try:
        db.execute(
            text("""
                INSERT INTO reviews (product_id, user_id, rating, title, body)
                VALUES (:pid, :uid, :rating, :title, :body)
            """),
            {"pid": product_id, "uid": user["id"],
             "rating": rating, "title": data.get("title"), "body": data.get("body")}
        )
        # Update average rating
        db.execute(
            text("""
                UPDATE products SET
                    rating = (SELECT AVG(rating) FROM reviews WHERE product_id=:pid),
                    review_count = (SELECT COUNT(*) FROM reviews WHERE product_id=:pid)
                WHERE id=:pid
            """),
            {"pid": product_id}
        )
        db.commit()
    except Exception:
        raise HTTPException(400, "You have already reviewed this product")

    redis_client.delete(f"product:{product_id}")
    return {"message": "Review added"}


@app.get("/health")
def health():
    return {"service": "product_service", "status": "ok"}

@app.get("/health")
def health():
    return {"status": "healthy"}