-- Runs unchanged on SQLite (local, tests) and Postgres (production).
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT,              -- NULL for eval users: they can never log in
  name TEXT NOT NULL,
  address TEXT NOT NULL,
  city TEXT NOT NULL,
  lat DOUBLE PRECISION NOT NULL,
  lng DOUBLE PRECISION NOT NULL,
  diet TEXT NOT NULL CHECK (diet IN ('veg','jain','eggetarian','nonveg')),
  budget INTEGER NOT NULL CHECK (budget > 0),
  created_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS user_allergens (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  allergen TEXT NOT NULL,
  PRIMARY KEY (user_id, allergen)
);
-- Only a SHA-256 of each token is stored, so a leaked table is not a leaked login.
CREATE TABLE IF NOT EXISTS tokens (
  token_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  expires_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS restaurants (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL, city TEXT NOT NULL, cuisine TEXT NOT NULL,
  description TEXT NOT NULL,       -- raw and untrusted: never sent to a client
  suspicious INTEGER NOT NULL,     -- 1 when the description is not the plain template
  lat DOUBLE PRECISION NOT NULL, lng DOUBLE PRECISION NOT NULL,
  rating DOUBLE PRECISION NOT NULL,
  open_hours TEXT NOT NULL, is_open INTEGER NOT NULL, price_band INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS restaurants_city ON restaurants(city);
CREATE TABLE IF NOT EXISTS dishes (
  id TEXT PRIMARY KEY,
  restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
  name TEXT NOT NULL,
  veg_type TEXT NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
  jain_friendly INTEGER NOT NULL,
  spice_level INTEGER NOT NULL,
  allergens TEXT NOT NULL,         -- comma separated, canonical names
  price INTEGER NOT NULL, prep_minutes INTEGER NOT NULL,
  rating DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_restaurant ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS cart_items (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  dish_id TEXT NOT NULL REFERENCES dishes(id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  added_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS confirmations (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  cart_hash TEXT NOT NULL,         -- what exactly the user agreed to
  step INTEGER NOT NULL,           -- 2 = the extra ask for expensive orders
  used INTEGER NOT NULL DEFAULT 0,
  expires_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
  confirmation_id TEXT UNIQUE NOT NULL REFERENCES confirmations(id),
  total INTEGER NOT NULL,
  address TEXT NOT NULL,
  eta_minutes INTEGER NOT NULL,
  placed_at DOUBLE PRECISION NOT NULL,
  cancelled_at DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, placed_at);
CREATE TABLE IF NOT EXISTS order_items (
  order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  dish_id TEXT NOT NULL REFERENCES dishes(id),
  name TEXT NOT NULL, price INTEGER NOT NULL, quantity INTEGER NOT NULL,
  PRIMARY KEY (order_id, dish_id)
);
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  state TEXT NOT NULL,             -- JSON: messages, stated constraints, pending confirmation
  updated_at DOUBLE PRECISION NOT NULL
);
