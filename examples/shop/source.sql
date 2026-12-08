-- Synthetic shop schema for the governed-ontology example. All data is made up.
CREATE SCHEMA IF NOT EXISTS shop;

CREATE TABLE shop.customers (id int PRIMARY KEY, name text NOT NULL, region text NOT NULL, email text);
CREATE TABLE shop.products  (id int PRIMARY KEY, name text NOT NULL, price numeric(10,2) NOT NULL);
CREATE TABLE shop.orders    (id int PRIMARY KEY,
                             customer_id int NOT NULL REFERENCES shop.customers(id),
                             product_id int NOT NULL REFERENCES shop.products(id),
                             quantity int NOT NULL);
CREATE TABLE shop.payments  (id int PRIMARY KEY,
                             order_id int NOT NULL REFERENCES shop.orders(id),
                             card_last4 text NOT NULL);

INSERT INTO shop.customers VALUES
  (1, 'Ada',   'north', 'ada@example.com'),
  (2, 'Brook', 'south', 'brook@example.com'),
  (3, 'Cyd',   'north', NULL);
INSERT INTO shop.products VALUES (10, 'Kettle', 39.90), (11, 'Teapot', 24.50);
INSERT INTO shop.orders   VALUES (100, 1, 10, 1), (101, 2, 11, 2), (102, 3, 11, 1);
INSERT INTO shop.payments VALUES (1000, 100, '4242'), (1001, 101, '1881');

-- Roles: three teams, one role per region for row-level access.
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['sales', 'support', 'finance', 'region_north', 'region_south', 'graph_admin', 'ontology_owner'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN EXECUTE format('CREATE ROLE %I NOLOGIN', r); END IF;
  END LOOP;
END $$;

GRANT USAGE ON SCHEMA shop TO sales, support, finance;
GRANT SELECT ON shop.customers, shop.products, shop.orders TO sales;
GRANT SELECT ON shop.customers, shop.products TO support;
GRANT SELECT (id, order_id) ON shop.payments TO support;   -- column-level only: governed-ontology warns
GRANT SELECT ON shop.orders, shop.payments, shop.customers TO finance;
