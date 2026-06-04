# 🛒 Unified Commerce Platform
### Enterprise Backend — Amazon + Flipkart + Myntra Style

Microservices-based e-commerce backend built with **FastAPI + PostgreSQL + Redis + Docker**

---

## 📁 Project Structure

```
unified_commerce_platform/
│
├── core_gateway/              ← API Gateway (port 8000)
│   ├── main.py                  Routes all requests to correct service
│   ├── Dockerfile
│   └── requirements.txt
│
├── services/
│   ├── user_service/          ← Auth + Profiles (port 8001)
│   │   ├── main.py
│   │   ├── Dockerfile
│   │   └── requirements.txt
│   │
│   ├── product_service/       ← Products + Inventory (port 8002)
│   │   ├── main.py
│   │   ├── Dockerfile
│   │   └── requirements.txt
│   │
│   └── order_service/         ← Cart + Orders + Payments (port 8003)
│       ├── main.py
│       ├── Dockerfile
│       └── requirements.txt
│
├── init_db.sql                ← All 14 tables created automatically
├── docker-compose.yml         ← Run everything with 1 command
└── README.md
```

---

## 🖥️ Step 1 — Software to Install

### Download Links

| Software | What it does | Download |
|----------|-------------|----------|
| **Docker Desktop** | Runs all services in containers | https://www.docker.com/products/docker-desktop/ |
| **VS Code** | Code editor | https://code.visualstudio.com/ |
| **Git** | Version control | https://git-scm.com/downloads |
| **Python 3.11** | (Optional for local dev) | https://www.python.org/downloads/ |

### Install Order (Windows / Mac / Linux)
1. Install **Docker Desktop** → open it → wait for green "Running" status
2. Install **VS Code**
3. Install **Git**
4. Restart your computer after installs

---

## 🚀 Step 2 — Run the Project (3 Commands Only!)

Open **Terminal** (or VS Code Terminal → Ctrl+\`)

```bash
# Step 1: Go to project folder
cd unified_commerce_platform

# Step 2: Start everything (first time takes 3-5 min to download images)
docker-compose up --build

# Step 3: Open in browser
# API Gateway:    http://localhost:8000/health
# User Service:   http://localhost:8001/docs
# Product Service:http://localhost:8002/docs
# Order Service:  http://localhost:8003/docs
```

> ✅ Each service has **Swagger UI** at `/docs` — test APIs directly in browser!

---

## 🔑 Step 3 — Test the APIs

### Register a User
```
POST http://localhost:8000/auth/register
Body:
{
  "email": "test@example.com",
  "username": "testuser",
  "full_name": "Test User",
  "password": "mypassword123"
}
```

### Login and Get Token
```
POST http://localhost:8000/auth/login
Form data:
  username: test@example.com
  password: mypassword123

Response gives you: access_token
```

### Use Token in All Requests
```
Header: Authorization: Bearer <your_token_here>
```

### Create a Product (Seller)
```
POST http://localhost:8000/products
Authorization: Bearer <token>
Body:
{
  "name": "iPhone 15",
  "price": 79999,
  "mrp": 89999,
  "brand": "Apple",
  "category_id": 1,
  "initial_stock": 100
}
```

### Search Products
```
GET http://localhost:8000/products/search?q=iphone
GET http://localhost:8000/products?category_id=1&min_price=1000&max_price=50000
```

### Place an Order
```
# 1. Add to cart
POST http://localhost:8000/cart
{ "product_id": 1, "quantity": 2 }

# 2. Place order
POST http://localhost:8000/orders
{ "address_id": 1 }

# 3. Pay
POST http://localhost:8000/payments
{ "order_id": 1, "method": "UPI" }
```

---

## 🏗️ Architecture — How it Works

```
Client (Browser/App)
        │
        ▼
   [API Gateway :8000]   ← Single entry point
        │
   ┌────┴────────────────┐
   │                     │                     │
   ▼                     ▼                     ▼
[User :8001]    [Product :8002]      [Order :8003]
   │                     │                     │
   └──────────┬──────────┘                     │
              ▼                                ▼
        [PostgreSQL]                        [Redis]
          Database                      Cache + Locks
```

---

## 💡 Interview Questions — Answers

### Q: 10 lakh users vachinappudu (1 million users) ela handle chestham?
**A:** Horizontal scaling — multiple Docker containers run the same service behind a load balancer (Nginx/AWS ALB). Each service is **stateless** (JWT auth, Redis cache) so any instance can handle any request.

### Q: Inventory lock ela chestham?
**A:** Two-layer locking:
1. **Redis lock**: `SET lock:inventory:{id} NX EX 10` — prevents two users from buying the same item simultaneously
2. **DB reserve**: `UPDATE inventory SET reserved = reserved + qty` — atomic SQL prevents race conditions
3. On payment success → deduct actual quantity. On failure → release reservation.

### Q: Redis enduku use chesam?
**A:**
- **Caching**: Product listings, category lists (reduces DB queries by 80%)
- **Distributed Locks**: Inventory locking during checkout
- **Session data**: User profile caching (300 sec TTL)
- **Rate limiting** (can be added): Count requests per IP per minute

### Q: Cache miss enti?
**A:** When Redis doesn't have the data (first request / TTL expired), the code falls through to PostgreSQL, fetches data, stores it back in Redis, and returns the result. Next request hits Redis (cache hit).

### Q: Payment rollback ela handle chestham?
**A:** If payment fails:
1. `UPDATE orders SET status='cancelled'`
2. `UPDATE inventory SET reserved = reserved - qty` (release lock)
3. Insert `payments` row with `status='failed'`
All in same DB transaction. User sees error message. Order is cleanly cancelled.

---

## 📊 Database Tables (14 Tables)

| Table | Purpose |
|-------|---------|
| users | Registration, login, roles |
| addresses | Delivery addresses |
| categories | Product categories (tree structure) |
| products | All product listings |
| product_images | Multiple images per product |
| inventory | Stock levels + reservations |
| orders | Order master records |
| order_items | Items in each order |
| payments | Payment transactions |
| reviews | Product ratings & reviews |
| cart_items | Shopping cart |
| wishlist | Saved for later |
| coupons | Discount codes |
| notifications | User notifications |

---

## 🌟 Production Features Implemented

| Feature | Where |
|---------|-------|
| JWT Authentication | user_service |
| Password Hashing (bcrypt) | user_service |
| Redis Caching | product_service, user_service |
| Inventory Lock (Redis + SQL) | order_service |
| Payment Rollback | order_service |
| Background Tasks | order_service (notifications) |
| Full-Text Search | product_service (PostgreSQL GIN) |
| Pagination | All list endpoints |
| Role-based Access | All services (customer/seller/admin) |
| API Versioning ready | Gateway routing |
| Health Checks | All services + docker-compose |
| Centralized Error Handling | HTTPException throughout |

---

## 🐙 Step 4 — Push to GitHub

```bash
# In unified_commerce_platform folder
git init
git add .
git commit -m "Initial commit: Unified Commerce Platform"

# Create repo on github.com → copy the URL
git remote add origin https://github.com/yourusername/unified-commerce-platform.git
git branch -M main
git push -u origin main
```

---

## ☁️ Step 5 — Deploy to Cloud (Free Tier)

### Option A: Railway.app (Easiest for beginners)
1. Go to https://railway.app → Sign in with GitHub
2. "New Project" → "Deploy from GitHub Repo"
3. Select your repo
4. Railway auto-detects docker-compose.yml and deploys!

### Option B: Render.com
1. Go to https://render.com
2. "New" → "Web Service" → Connect GitHub
3. Each service deploys separately (free tier = 3 services)

### Option C: AWS EC2 (Production)
```bash
# On EC2 instance
sudo apt update
sudo apt install docker.io docker-compose -y
git clone your-repo-url
cd unified_commerce_platform
docker-compose up -d
```

---

## 🔧 VS Code Extensions to Install
- **Docker** (Microsoft) — manage containers
- **REST Client** — test APIs inside VS Code
- **Python** (Microsoft) — syntax highlighting
- **GitLens** — better Git integration

---

## 📱 Quick Test with curl

```bash
# Register
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"me@test.com","username":"me","password":"pass123"}'

# Login
curl -X POST http://localhost:8000/auth/login \
  -d "username=me@test.com&password=pass123"

# Get products
curl http://localhost:8000/products
```

---

## 🛑 Stop the Project

```bash
# Stop all containers
docker-compose down

# Stop + delete database data (fresh start)
docker-compose down -v
```

---

*Built with FastAPI • PostgreSQL • Redis • Docker*
#   u n i f i e d - c o m m e r c e - p l a t f o r m  
 