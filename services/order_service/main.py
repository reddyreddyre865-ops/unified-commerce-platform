"""
services/order_service/main.py
================================
Handles:
  - Cart management
  - Order placement with inventory lock (Redis + DB)
  - Payment simulation (UPI / Card / COD)
  - Order status tracking
  - Payment rollback on failure
"""

from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session
from pydantic import BaseModel
from jose import jwt, JWTError
from typing import Optional, List
import redis
import json
import os
import time

# ─── App Setup ────────────────────────────────────────────────
app = FastAPI(title="Order Service", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ucpuser:ucppassword@localhost:5432/ucpdb")
REDIS_URL    = os.getenv("REDIS_URL", "redis://localhost:6379")
SECRET_KEY   = os.getenv("SECRET_KEY", "dev-secret-key")
ALGORITHM    = "HS256"

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
redis_client = redis.from_url(REDIS_URL, decode_responses=True)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(token: str = Depends(oauth2_scheme)) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return {"id": int(payload["sub"]), "role": payload.get("role", "customer")}
    except JWTError:
        raise HTTPException(401, "Invalid token")


# ─── Schemas ──────────────────────────────────────────────────
class CartAdd(BaseModel):
    product_id: int
    quantity: int = 1

class OrderPlace(BaseModel):
    address_id: int
    coupon_code: Optional[str] = None
    notes: Optional[str] = None

class PaymentRequest(BaseModel):
    order_id: int
    method: str      # UPI / Card / COD / NetBanking / Wallet
    gateway_txn_id: Optional[str] = None  # Simulated transaction ID


# ─── CART ENDPOINTS ───────────────────────────────────────────
@app.get("/cart")
def view_cart(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Get cart with product details and total."""
    rows = db.execute(
        text("""
            SELECT ci.*, p.name, p.price, p.brand,
                   (ci.quantity * p.price) AS subtotal,
                   inv.quantity AS stock_available
            FROM cart_items ci
            JOIN products p ON p.id = ci.product_id
            LEFT JOIN inventory inv ON inv.product_id = ci.product_id
            WHERE ci.user_id = :uid
        """),
        {"uid": user["id"]}
    ).fetchall()

    items = [dict(r._mapping) for r in rows]
    total = sum(item["subtotal"] for item in items)
    return {"items": items, "total": round(total, 2), "item_count": len(items)}


@app.post("/cart")
def add_to_cart(data: CartAdd, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add product to cart. If already exists, increment quantity."""
    # Check stock
    inv = db.execute(
        text("SELECT quantity, reserved FROM inventory WHERE product_id=:pid"),
        {"pid": data.product_id}
    ).fetchone()
    if not inv:
        raise HTTPException(404, "Product not found")
    available = inv.quantity - inv.reserved
    if available < data.quantity:
        raise HTTPException(400, f"Only {available} units available")

    db.execute(
        text("""
            INSERT INTO cart_items (user_id, product_id, quantity)
            VALUES (:uid, :pid, :qty)
            ON CONFLICT (user_id, product_id)
            DO UPDATE SET quantity = cart_items.quantity + :qty
        """),
        {"uid": user["id"], "pid": data.product_id, "qty": data.quantity}
    )
    db.commit()
    return {"message": "Added to cart"}


@app.put("/cart/{product_id}")
def update_cart(
    product_id: int,
    data: dict,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Set exact quantity. If 0 → remove item."""
    qty = data.get("quantity", 1)
    if qty <= 0:
        db.execute(
            text("DELETE FROM cart_items WHERE user_id=:uid AND product_id=:pid"),
            {"uid": user["id"], "pid": product_id}
        )
    else:
        db.execute(
            text("UPDATE cart_items SET quantity=:qty WHERE user_id=:uid AND product_id=:pid"),
            {"qty": qty, "uid": user["id"], "pid": product_id}
        )
    db.commit()
    return {"message": "Cart updated"}


@app.delete("/cart/{product_id}")
def remove_from_cart(product_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(
        text("DELETE FROM cart_items WHERE user_id=:uid AND product_id=:pid"),
        {"uid": user["id"], "pid": product_id}
    )
    db.commit()
    return {"message": "Item removed from cart"}


@app.delete("/cart")
def clear_cart(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(text("DELETE FROM cart_items WHERE user_id=:uid"), {"uid": user["id"]})
    db.commit()
    return {"message": "Cart cleared"}


# ─── ORDER ENDPOINTS ──────────────────────────────────────────
@app.post("/orders", status_code=201)
def place_order(
    data: OrderPlace,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Place order from cart.
    Steps:
      1. Get cart items
      2. Lock inventory (reserve in DB) — prevents overselling
      3. Apply coupon if any
      4. Create order + order_items rows
      5. Clear cart
      6. Send notification (background task)
    """
    # 1. Get cart
    cart = db.execute(
        text("""
            SELECT ci.product_id, ci.quantity, p.price, p.name
            FROM cart_items ci JOIN products p ON p.id = ci.product_id
            WHERE ci.user_id = :uid
        """),
        {"uid": user["id"]}
    ).fetchall()

    if not cart:
        raise HTTPException(400, "Cart is empty")

    # 2. Lock inventory using Redis distributed lock
    lock_keys = []
    for item in cart:
        lock_key = f"lock:inventory:{item.product_id}"
        # Try to acquire lock (10 second expiry)
        acquired = redis_client.set(lock_key, user["id"], nx=True, ex=10)
        if not acquired:
            # Release already-acquired locks before raising
            for lk in lock_keys:
                redis_client.delete(lk)
            raise HTTPException(409, f"Product {item.product_id} is being purchased by someone else. Try again.")
        lock_keys.append(lock_key)

    try:
        # 3. Check & reserve stock in DB
        for item in cart:
            inv = db.execute(
                text("SELECT quantity, reserved FROM inventory WHERE product_id=:pid FOR UPDATE"),
                {"pid": item.product_id}
            ).fetchone()
            available = inv.quantity - inv.reserved
            if available < item.quantity:
                raise HTTPException(400, f"Insufficient stock for '{item.name}'. Available: {available}")

            db.execute(
                text("UPDATE inventory SET reserved = reserved + :qty WHERE product_id=:pid"),
                {"qty": item.quantity, "pid": item.product_id}
            )

        # 4. Apply coupon
        discount = 0.0
        total = sum(i.price * i.quantity for i in cart)

        if data.coupon_code:
            coupon = db.execute(
                text("""
                    SELECT * FROM coupons WHERE code=:code AND is_active=TRUE
                    AND (valid_till IS NULL OR valid_till > NOW())
                    AND used_count < max_uses
                """),
                {"code": data.coupon_code}
            ).fetchone()
            if coupon:
                if total >= coupon.min_order:
                    discount = (total * coupon.discount_value / 100) if coupon.discount_type == "percent" \
                               else coupon.discount_value
                    db.execute(
                        text("UPDATE coupons SET used_count = used_count + 1 WHERE id=:id"),
                        {"id": coupon.id}
                    )

        final_amount = round(total - discount, 2)

        # 5. Create order
        order_result = db.execute(
            text("""
                INSERT INTO orders (user_id, address_id, total_amount, discount, final_amount, notes)
                VALUES (:uid, :addr, :total, :discount, :final, :notes)
                RETURNING *
            """),
            {
                "uid": user["id"], "addr": data.address_id,
                "total": total, "discount": discount,
                "final": final_amount, "notes": data.notes
            }
        )
        order = dict(order_result.fetchone()._mapping)

        # Create order items
        for item in cart:
            subtotal = item.price * item.quantity
            db.execute(
                text("""
                    INSERT INTO order_items (order_id, product_id, quantity, unit_price, subtotal)
                    VALUES (:oid, :pid, :qty, :price, :subtotal)
                """),
                {"oid": order["id"], "pid": item.product_id,
                 "qty": item.quantity, "price": item.price, "subtotal": subtotal}
            )

        # 6. Clear cart
        db.execute(text("DELETE FROM cart_items WHERE user_id=:uid"), {"uid": user["id"]})
        db.commit()

        # 7. Background: send notification
        background_tasks.add_task(send_order_notification, user["id"], order["id"], db)

    finally:
        # Always release Redis locks
        for lk in lock_keys:
            redis_client.delete(lk)

    return {
        "message": "Order placed successfully",
        "order_id": order["id"],
        "total": total,
        "discount": discount,
        "final_amount": final_amount
    }


def send_order_notification(user_id: int, order_id: int, db):
    """Background task: insert a notification row."""
    try:
        new_db = SessionLocal()
        new_db.execute(
            text("""
                INSERT INTO notifications (user_id, title, message, type)
                VALUES (:uid, :title, :msg, 'order')
            """),
            {
                "uid": user_id,
                "title": "Order Confirmed!",
                "msg": f"Your order #{order_id} has been placed successfully."
            }
        )
        new_db.commit()
        new_db.close()
    except Exception:
        pass  # Notification failure should not crash the main request


@app.get("/orders")
def list_orders(
    page: int = 1,
    limit: int = 10,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """User sees their own orders. Admin sees all."""
    offset = (page - 1) * limit

    if user["role"] == "admin":
        rows = db.execute(
            text("SELECT * FROM orders ORDER BY created_at DESC LIMIT :l OFFSET :o"),
            {"l": limit, "o": offset}
        ).fetchall()
        total = db.execute(text("SELECT COUNT(*) FROM orders")).scalar()
    else:
        rows = db.execute(
            text("SELECT * FROM orders WHERE user_id=:uid ORDER BY created_at DESC LIMIT :l OFFSET :o"),
            {"uid": user["id"], "l": limit, "o": offset}
        ).fetchall()
        total = db.execute(
            text("SELECT COUNT(*) FROM orders WHERE user_id=:uid"), {"uid": user["id"]}
        ).scalar()

    return {"total": total, "page": page, "orders": [dict(r._mapping) for r in rows]}


@app.get("/orders/{order_id}")
def get_order(order_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Get order with all items."""
    order = db.execute(
        text("SELECT * FROM orders WHERE id=:id"), {"id": order_id}
    ).fetchone()

    if not order:
        raise HTTPException(404, "Order not found")

    # Authorization
    if order.user_id != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "Not your order")

    items = db.execute(
        text("""
            SELECT oi.*, p.name, p.brand FROM order_items oi
            JOIN products p ON p.id = oi.product_id
            WHERE oi.order_id=:oid
        """),
        {"oid": order_id}
    ).fetchall()

    payment = db.execute(
        text("SELECT * FROM payments WHERE order_id=:oid ORDER BY created_at DESC LIMIT 1"),
        {"oid": order_id}
    ).fetchone()

    return {
        "order": dict(order._mapping),
        "items": [dict(i._mapping) for i in items],
        "payment": dict(payment._mapping) if payment else None
    }


@app.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Cancel order and release reserved inventory."""
    order = db.execute(text("SELECT * FROM orders WHERE id=:id"), {"id": order_id}).fetchone()
    if not order:
        raise HTTPException(404, "Order not found")
    if order.user_id != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "Not your order")
    if order.status in ("shipped", "delivered"):
        raise HTTPException(400, "Cannot cancel a shipped/delivered order")

    # Release reserved inventory
    items = db.execute(
        text("SELECT * FROM order_items WHERE order_id=:oid"), {"oid": order_id}
    ).fetchall()

    for item in items:
        db.execute(
            text("UPDATE inventory SET reserved = GREATEST(0, reserved - :qty) WHERE product_id=:pid"),
            {"qty": item.quantity, "pid": item.product_id}
        )

    db.execute(
        text("UPDATE orders SET status='cancelled' WHERE id=:id"), {"id": order_id}
    )
    db.commit()
    return {"message": "Order cancelled and inventory released"}


# ─── PAYMENT ENDPOINTS ────────────────────────────────────────
@app.post("/payments")
def process_payment(
    data: PaymentRequest,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Simulate payment processing.
    - Success → deduct from inventory (reserved → sold)
    - Failure → rollback reservation
    """
    order = db.execute(text("SELECT * FROM orders WHERE id=:id"), {"id": data.order_id}).fetchone()
    if not order:
        raise HTTPException(404, "Order not found")
    if order.user_id != user["id"]:
        raise HTTPException(403, "Not your order")
    if order.status != "pending":
        raise HTTPException(400, f"Order already {order.status}")

    # Simulate payment gateway (90% success for demo)
    import random
    payment_success = data.method == "COD" or random.random() < 0.9

    if payment_success:
        # Commit inventory: reduce reserved AND actual quantity
        items = db.execute(
            text("SELECT * FROM order_items WHERE order_id=:oid"), {"oid": data.order_id}
        ).fetchall()

        for item in items:
            db.execute(
                text("""
                    UPDATE inventory
                    SET quantity = quantity - :qty,
                        reserved = GREATEST(0, reserved - :qty)
                    WHERE product_id=:pid
                """),
                {"qty": item.quantity, "pid": item.product_id}
            )

        db.execute(
            text("UPDATE orders SET status='confirmed' WHERE id=:id"), {"id": data.order_id}
        )
        payment_status = "success"
    else:
        # ROLLBACK: release reservation
        items = db.execute(
            text("SELECT * FROM order_items WHERE order_id=:oid"), {"oid": data.order_id}
        ).fetchall()
        for item in items:
            db.execute(
                text("UPDATE inventory SET reserved = GREATEST(0, reserved - :qty) WHERE product_id=:pid"),
                {"qty": item.quantity, "pid": item.product_id}
            )
        db.execute(
            text("UPDATE orders SET status='cancelled' WHERE id=:id"), {"id": data.order_id}
        )
        payment_status = "failed"

    # Save payment record
    txn_id = data.gateway_txn_id or f"TXN{int(time.time())}{data.order_id}"
    db.execute(
        text("""
            INSERT INTO payments (order_id, amount, method, status, gateway_txn_id)
            VALUES (:oid, :amount, :method, :status, :txn_id)
        """),
        {
            "oid": data.order_id,
            "amount": order.final_amount,
            "method": data.method,
            "status": payment_status,
            "txn_id": txn_id
        }
    )
    db.commit()

    if not payment_success:
        raise HTTPException(402, f"Payment failed. Transaction: {txn_id}. Order cancelled.")

    return {
        "message": "Payment successful",
        "transaction_id": txn_id,
        "order_status": "confirmed",
        "amount_paid": order.final_amount
    }


# ─── NOTIFICATIONS ────────────────────────────────────────────
@app.get("/notifications")
def get_notifications(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.execute(
        text("SELECT * FROM notifications WHERE user_id=:uid ORDER BY created_at DESC LIMIT 50"),
        {"uid": user["id"]}
    ).fetchall()
    return [dict(r._mapping) for r in rows]


@app.post("/notifications/{notif_id}/read")
def mark_read(notif_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(
        text("UPDATE notifications SET is_read=TRUE WHERE id=:id AND user_id=:uid"),
        {"id": notif_id, "uid": user["id"]}
    )
    db.commit()
    return {"message": "Marked as read"}


@app.get("/health")
def health():
    return {"service": "order_service", "status": "ok"}

@app.get("/health")
def health():
    return {"status": "healthy"}