-- Lesson 4, part A: SQL by hand. Run it with:
--   docker compose exec -T postgres psql -U tea -d tea < sql/lesson4_orders.sql
-- or open an interactive session:
--   docker compose exec postgres psql -U tea -d tea
-- (type \dt to list tables, \d orders to describe one, \q to quit)

-- TODO 1: create a table `orders` with columns:
--   id          text, primary key           (like 'T-1002')
--   status      text, not null              ('processing', 'shipped', 'delivered')
--   carrier     text                        (may be empty)
--   eta         date                        (may be empty)
--   created_at  timestamptz, not null, default now()

CREATE TABLE orders (
    id text PRIMARY KEY,
    status text NOT NULL,
    carrier text,
    eta date,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- TODO 2: insert the three orders from lessons/lesson3_agent_loop.py (ORDERS).
ORDERS = {
    "T-1001": {"status": "delivered", "delivered_on": "2026-11-28"},
    "T-1002": {"status": "shipped", "carrier": "DHL", "eta": "2026-12-10"},
    "T-1003": {"status": "processing"},
}

INSERT INTO orders (id, status, carrier, eta, created_at) VALUES
    ('T-1001', 'delivered', NULL, '2026-11-28', now()),
    ('T-1002', 'shipped', 'DHL', '2026-12-10', now()),
    ('T-1003', 'processing', NULL, NULL, now());
-- TODO 3: write the query that answers "where is order T-1002?"
SELECT * FROM orders WHERE id = 'T-1002';
-- TODO 4: write a query that counts orders per status.
SELECT status, COUNT(*) AS order_count FROM orders GROUP BY status;
