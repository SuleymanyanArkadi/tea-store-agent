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

-- TODO 2: insert the three orders from lessons/lesson3_agent_loop.py (ORDERS).

-- TODO 3: write the query that answers "where is order T-1002?"

-- TODO 4: write a query that counts orders per status.
