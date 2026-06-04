-- ═══════════════════════════════════════════════════════════════
--  Unified Commerce Platform — Database Schema
--  Run automatically by Docker on first startup
-- ═══════════════════════════════════════════════════════════════

-- ─── USERS ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id          SERIAL PRIMARY KEY,
    email       VARCHAR(255) UNIQUE NOT NULL,
    username    VARCHAR(100) UNIQUE NOT NULL,
    full_name   VARCHAR(255),
    hashed_password VARCHAR(255) NOT NULL,
    role        VARCHAR(20) DEFAULT 'customer',   -- customer / seller / admin
    is_active   BOOLEAN DEFAULT TRUE,
    created_at  TIMESTAMP DEFAULT NOW(),
    updated_at  TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);

-- ─── ADDRESSES ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS addresses (
    id          SERIAL PRIMARY KEY,
    user_id     INT REFERENCES users(id) ON DELETE CASCADE,
    label       VARCHAR(50) DEFAULT 'Home',
    street      TEXT NOT NULL,
    city        VARCHAR(100) NOT NULL,
    state       VARCHAR(100) NOT NULL,
    pincode     VARCHAR(10) NOT NULL,
    country     VARCHAR(50) DEFAULT 'India',
    is_default  BOOLEAN DEFAULT FALSE,
    created_at  TIMESTAMP DEFAULT NOW()
);

-- ─── CATEGORIES ───────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS categories (
    id          SERIAL PRIMARY KEY,
    name        VARCHAR(100) UNIQUE NOT NULL,
    slug        VARCHAR(100) UNIQUE NOT NULL,
    parent_id   INT REFERENCES categories(id),
    created_at  TIMESTAMP DEFAULT NOW()
);

-- ─── PRODUCTS ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS products (
    id              SERIAL PRIMARY KEY,
    seller_id       INT REFERENCES users(id),
    category_id     INT REFERENCES categories(id),
    name            VARCHAR(255) NOT NULL,
    slug            VARCHAR(255) UNIQUE NOT NULL,
    description     TEXT,
    price           DECIMAL(12,2) NOT NULL,
    mrp             DECIMAL(12,2),
    brand           VARCHAR(100),
    sku             VARCHAR(100) UNIQUE,
    is_active       BOOLEAN DEFAULT TRUE,
    rating          DECIMAL(3,2) DEFAULT 0.0,
    review_count    INT DEFAULT 0,
    created_at      TIMESTAMP DEFAULT NOW(),
    updated_at      TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category_id);
CREATE INDEX IF NOT EXISTS idx_products_seller ON products(seller_id);
CREATE INDEX IF NOT EXISTS idx_products_name ON products USING GIN (to_tsvector('english', name));

-- ─── PRODUCT IMAGES ───────────────────────────────────────────
CREATE TABLE IF NOT EXISTS product_images (
    id          SERIAL PRIMARY KEY,
    product_id  INT REFERENCES products(id) ON DELETE CASCADE,
    url         TEXT NOT NULL,
    is_primary  BOOLEAN DEFAULT FALSE
);

-- ─── INVENTORY ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS inventory (
    id              SERIAL PRIMARY KEY,
    product_id      INT REFERENCES products(id) ON DELETE CASCADE UNIQUE,
    quantity        INT NOT NULL DEFAULT 0,
    reserved        INT NOT NULL DEFAULT 0,      -- locked during checkout
    warehouse       VARCHAR(100) DEFAULT 'Main',
    updated_at      TIMESTAMP DEFAULT NOW()
);

-- ─── ORDERS ───────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS orders (
    id              SERIAL PRIMARY KEY,
    user_id         INT REFERENCES users(id),
    address_id      INT REFERENCES addresses(id),
    status          VARCHAR(30) DEFAULT 'pending',
    -- pending → confirmed → shipped → delivered → cancelled / returned
    total_amount    DECIMAL(12,2) NOT NULL,
    discount        DECIMAL(12,2) DEFAULT 0,
    final_amount    DECIMAL(12,2) NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMP DEFAULT NOW(),
    updated_at      TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

-- ─── ORDER ITEMS ──────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS order_items (
    id          SERIAL PRIMARY KEY,
    order_id    INT REFERENCES orders(id) ON DELETE CASCADE,
    product_id  INT REFERENCES products(id),
    quantity    INT NOT NULL,
    unit_price  DECIMAL(12,2) NOT NULL,
    subtotal    DECIMAL(12,2) NOT NULL
);

-- ─── PAYMENTS ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS payments (
    id              SERIAL PRIMARY KEY,
    order_id        INT REFERENCES orders(id),
    amount          DECIMAL(12,2) NOT NULL,
    method          VARCHAR(30),    -- UPI / Card / NetBanking / COD / Wallet
    status          VARCHAR(20) DEFAULT 'pending',   -- pending / success / failed / refunded
    gateway_txn_id  VARCHAR(255),
    created_at      TIMESTAMP DEFAULT NOW(),
    updated_at      TIMESTAMP DEFAULT NOW()
);

-- ─── REVIEWS ──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS reviews (
    id          SERIAL PRIMARY KEY,
    product_id  INT REFERENCES products(id) ON DELETE CASCADE,
    user_id     INT REFERENCES users(id),
    rating      INT CHECK (rating BETWEEN 1 AND 5),
    title       VARCHAR(255),
    body        TEXT,
    created_at  TIMESTAMP DEFAULT NOW(),
    UNIQUE(product_id, user_id)
);

-- ─── CART ─────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS cart_items (
    id          SERIAL PRIMARY KEY,
    user_id     INT REFERENCES users(id) ON DELETE CASCADE,
    product_id  INT REFERENCES products(id) ON DELETE CASCADE,
    quantity    INT NOT NULL DEFAULT 1,
    added_at    TIMESTAMP DEFAULT NOW(),
    UNIQUE(user_id, product_id)
);

-- ─── WISHLIST ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wishlist (
    id          SERIAL PRIMARY KEY,
    user_id     INT REFERENCES users(id) ON DELETE CASCADE,
    product_id  INT REFERENCES products(id) ON DELETE CASCADE,
    added_at    TIMESTAMP DEFAULT NOW(),
    UNIQUE(user_id, product_id)
);

-- ─── COUPONS ──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS coupons (
    id              SERIAL PRIMARY KEY,
    code            VARCHAR(50) UNIQUE NOT NULL,
    discount_type   VARCHAR(10) DEFAULT 'percent',   -- percent / flat
    discount_value  DECIMAL(10,2) NOT NULL,
    min_order       DECIMAL(10,2) DEFAULT 0,
    max_uses        INT DEFAULT 100,
    used_count      INT DEFAULT 0,
    valid_till      TIMESTAMP,
    is_active       BOOLEAN DEFAULT TRUE
);

-- ─── NOTIFICATIONS ────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS notifications (
    id          SERIAL PRIMARY KEY,
    user_id     INT REFERENCES users(id) ON DELETE CASCADE,
    title       VARCHAR(255),
    message     TEXT,
    type        VARCHAR(30) DEFAULT 'info',   -- info / order / promo / alert
    is_read     BOOLEAN DEFAULT FALSE,
    created_at  TIMESTAMP DEFAULT NOW()
);

-- ─── SEED DATA ────────────────────────────────────────────────
INSERT INTO categories (name, slug) VALUES
  ('Electronics',   'electronics'),
  ('Fashion',       'fashion'),
  ('Home & Kitchen','home-kitchen'),
  ('Books',         'books'),
  ('Sports',        'sports')
ON CONFLICT DO NOTHING;

-- Demo admin user  (password = "admin123" bcrypt hash)
INSERT INTO users (email, username, full_name, hashed_password, role) VALUES
  ('admin@ucp.com', 'admin', 'Platform Admin',
   '$2b$12$EixZaYVK1fsbw1ZfbX3OXePaWxn96p36WQoeG6Lruj3vjPGga31lW', 'admin')
ON CONFLICT DO NOTHING;
