"""
services/user_service/main.py
==============================
Handles:
  - User registration & login (JWT)
  - Profile management
  - Address CRUD
  - Redis caching for user sessions
"""

from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session
from pydantic import BaseModel, EmailStr
from passlib.context import CryptContext
from jose import jwt, JWTError
from datetime import datetime, timedelta
from typing import Optional, List
import redis
import json
import os

# ─── App Setup ────────────────────────────────────────────────
app = FastAPI(title="User Service", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ─── Config ───────────────────────────────────────────────────
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ucpuser:ucppassword@localhost:5432/ucpdb")
REDIS_URL    = os.getenv("REDIS_URL", "redis://localhost:6379")
SECRET_KEY   = os.getenv("SECRET_KEY", "dev-secret-key")
ALGORITHM    = "HS256"
TOKEN_EXPIRE_MINUTES = 60 * 24   # 1 day

# ─── Database ─────────────────────────────────────────────────
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# ─── Redis ────────────────────────────────────────────────────
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# ─── Password Hashing ─────────────────────────────────────────
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


# ─── Pydantic Schemas ─────────────────────────────────────────
class UserRegister(BaseModel):
    email: EmailStr
    username: str
    full_name: Optional[str] = None
    password: str

class UserLogin(BaseModel):
    email: str
    password: str

class UserOut(BaseModel):
    id: int
    email: str
    username: str
    full_name: Optional[str]
    role: str
    is_active: bool
    created_at: datetime

class AddressCreate(BaseModel):
    label: Optional[str] = "Home"
    street: str
    city: str
    state: str
    pincode: str
    country: Optional[str] = "India"
    is_default: Optional[bool] = False

class PasswordChange(BaseModel):
    old_password: str
    new_password: str


# ─── JWT Helpers ──────────────────────────────────────────────
def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    to_encode["exp"] = datetime.utcnow() + timedelta(minutes=TOKEN_EXPIRE_MINUTES)
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    """Decode JWT, check Redis blacklist, return user row."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: int = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    # Check Redis cache first
    cached = redis_client.get(f"user:{user_id}")
    if cached:
        return json.loads(cached)

    user = db.execute(text("SELECT * FROM users WHERE id = :id"), {"id": int(user_id)}).fetchone()
    if not user:
        raise credentials_exception

    user_dict = dict(user._mapping)
    redis_client.setex(f"user:{user_id}", 300, json.dumps(user_dict, default=str))  # cache 5 min
    return user_dict


# ─── AUTH ENDPOINTS ───────────────────────────────────────────
@app.post("/auth/register", status_code=201)
def register(data: UserRegister, db: Session = Depends(get_db)):
    """Register a new user."""
    # Check duplicate
    existing = db.execute(
        text("SELECT id FROM users WHERE email=:e OR username=:u"),
        {"e": data.email, "u": data.username}
    ).fetchone()
    if existing:
        raise HTTPException(400, "Email or username already taken")

    hashed = pwd_context.hash(data.password)
    result = db.execute(
        text("""
            INSERT INTO users (email, username, full_name, hashed_password)
            VALUES (:email, :username, :full_name, :hashed_password)
            RETURNING id, email, username, full_name, role, is_active, created_at
        """),
        {"email": data.email, "username": data.username,
         "full_name": data.full_name, "hashed_password": hashed}
    )
    db.commit()
    user = dict(result.fetchone()._mapping)
    return {"message": "Registration successful", "user": user}


@app.post("/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Login with email+password, returns JWT token."""
    user = db.execute(
        text("SELECT * FROM users WHERE email=:email OR username=:username"),
        {"email": form.username, "username": form.username}
    ).fetchone()

    if not user or not pwd_context.verify(form.password, user.hashed_password):
        raise HTTPException(401, "Invalid credentials")

    if not user.is_active:
        raise HTTPException(403, "Account is deactivated")

    token = create_access_token({"sub": str(user.id), "role": user.role})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user.id,
        "role": user.role
    }


# ─── USER PROFILE ENDPOINTS ───────────────────────────────────
@app.get("/users/me")
def get_my_profile(current_user: dict = Depends(get_current_user)):
    """Get logged-in user's profile."""
    current_user.pop("hashed_password", None)
    return current_user


@app.put("/users/me")
def update_profile(
    data: dict,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Update name or email."""
    allowed = {k: v for k, v in data.items() if k in ("full_name", "email")}
    if not allowed:
        raise HTTPException(400, "No valid fields to update")

    set_clause = ", ".join(f"{k} = :{k}" for k in allowed)
    allowed["id"] = current_user["id"]
    db.execute(text(f"UPDATE users SET {set_clause} WHERE id = :id"), allowed)
    db.commit()

    # Invalidate Redis cache
    redis_client.delete(f"user:{current_user['id']}")
    return {"message": "Profile updated"}


@app.post("/users/me/change-password")
def change_password(
    data: PasswordChange,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    user = db.execute(text("SELECT * FROM users WHERE id=:id"), {"id": current_user["id"]}).fetchone()
    if not pwd_context.verify(data.old_password, user.hashed_password):
        raise HTTPException(400, "Old password is incorrect")

    new_hash = pwd_context.hash(data.new_password)
    db.execute(text("UPDATE users SET hashed_password=:h WHERE id=:id"),
               {"h": new_hash, "id": current_user["id"]})
    db.commit()
    redis_client.delete(f"user:{current_user['id']}")
    return {"message": "Password changed successfully"}


# ─── ADDRESS ENDPOINTS ────────────────────────────────────────
@app.get("/users/me/addresses")
def get_addresses(current_user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.execute(
        text("SELECT * FROM addresses WHERE user_id=:uid ORDER BY is_default DESC"),
        {"uid": current_user["id"]}
    ).fetchall()
    return [dict(r._mapping) for r in rows]


@app.post("/users/me/addresses", status_code=201)
def add_address(
    data: AddressCreate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if data.is_default:
        # Remove existing default
        db.execute(
            text("UPDATE addresses SET is_default=FALSE WHERE user_id=:uid"),
            {"uid": current_user["id"]}
        )

    result = db.execute(
        text("""
            INSERT INTO addresses (user_id, label, street, city, state, pincode, country, is_default)
            VALUES (:user_id, :label, :street, :city, :state, :pincode, :country, :is_default)
            RETURNING *
        """),
        {**data.dict(), "user_id": current_user["id"]}
    )
    db.commit()
    return dict(result.fetchone()._mapping)


@app.delete("/users/me/addresses/{address_id}")
def delete_address(
    address_id: int,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    result = db.execute(
        text("DELETE FROM addresses WHERE id=:id AND user_id=:uid RETURNING id"),
        {"id": address_id, "uid": current_user["id"]}
    )
    db.commit()
    if not result.fetchone():
        raise HTTPException(404, "Address not found")
    return {"message": "Address deleted"}


# ─── ADMIN ENDPOINTS ──────────────────────────────────────────
@app.get("/users")
def list_users(
    page: int = 1,
    limit: int = 20,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Admin only: list all users with pagination."""
    if current_user["role"] != "admin":
        raise HTTPException(403, "Admin access required")

    offset = (page - 1) * limit
    rows = db.execute(
        text("SELECT id, email, username, full_name, role, is_active, created_at FROM users LIMIT :l OFFSET :o"),
        {"l": limit, "o": offset}
    ).fetchall()
    total = db.execute(text("SELECT COUNT(*) FROM users")).scalar()
    return {"total": total, "page": page, "limit": limit, "users": [dict(r._mapping) for r in rows]}


@app.get("/health")
def health():
    return {"service": "user_service", "status": "ok"}

@app.get("/health")
def health():
    return {"status": "healthy"}