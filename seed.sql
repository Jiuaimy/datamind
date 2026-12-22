-- Synthetic retail cohort. Amounts in yuan. A paid order has exactly one payment.
CREATE TABLE IF NOT EXISTS customers(id int PRIMARY KEY, region text NOT NULL);
CREATE TABLE IF NOT EXISTS products(id int PRIMARY KEY, category text NOT NULL);
CREATE TABLE IF NOT EXISTS orders(id int PRIMARY KEY, customer_id int REFERENCES customers,
 product_id int REFERENCES products, ordered_on date NOT NULL);
CREATE TABLE IF NOT EXISTS payments(order_id int PRIMARY KEY REFERENCES orders, amount numeric(12,2) NOT NULL);
CREATE TABLE IF NOT EXISTS refunds(id int PRIMARY KEY, order_id int REFERENCES payments, amount numeric(12,2) NOT NULL);

INSERT INTO customers SELECT i, (ARRAY['华东','华南','华北','西南','华中'])[1+i%5]
 FROM generate_series(1,500) i ON CONFLICT DO NOTHING;
INSERT INTO products SELECT i, (ARRAY['家居','数码','服饰'])[1+i%3]
 FROM generate_series(1,45) i ON CONFLICT DO NOTHING;
INSERT INTO orders SELECT i,1+(i*17)%500,1+(i*7)%45,DATE '2025-01-01'+((i*73+i/23)%365)
 FROM generate_series(1,12000) i ON CONFLICT DO NOTHING;
INSERT INTO payments SELECT id, 20+(id*83%17000)/10.0 FROM orders WHERE id%13<>0 ON CONFLICT DO NOTHING;
INSERT INTO refunds SELECT order_id,order_id,round(amount*.4,2) FROM payments WHERE order_id%11=0 ON CONFLICT DO NOTHING;
INSERT INTO refunds SELECT 20000+order_id,order_id,round(amount*.3,2) FROM payments WHERE order_id%33=0 ON CONFLICT DO NOTHING;

-- Store channel and shipment as separate synthetic business facts.
CREATE TABLE IF NOT EXISTS order_channels(order_id int PRIMARY KEY REFERENCES orders, channel text NOT NULL);
CREATE TABLE IF NOT EXISTS shipments(order_id int PRIMARY KEY REFERENCES orders, shipped_on date NOT NULL);
INSERT INTO order_channels SELECT id, (ARRAY['直营','平台','小程序'])[1+id%3]
 FROM orders ON CONFLICT DO NOTHING;
INSERT INTO shipments SELECT o.id, o.ordered_on + (1+o.id%7)
 FROM orders o JOIN payments p ON p.order_id=o.id WHERE o.id%8<>0 ON CONFLICT DO NOTHING;

CREATE OR REPLACE VIEW sales AS
 SELECT o.id AS order_id, o.ordered_on, c.region, p.category, pay.amount AS gmv,
 coalesce(r.refunded,0) AS refunded, ch.channel, sh.shipped_on
 FROM orders o JOIN customers c ON c.id=o.customer_id JOIN products p ON p.id=o.product_id
 JOIN payments pay ON pay.order_id=o.id
 LEFT JOIN order_channels ch ON ch.order_id=o.id
 LEFT JOIN shipments sh ON sh.order_id=o.id
 LEFT JOIN (SELECT order_id,sum(amount) refunded FROM refunds GROUP BY order_id) r ON r.order_id=o.id;
ALTER ROLE dm_reader SET default_transaction_read_only=on;
ALTER ROLE dm_reader SET statement_timeout='3s';
REVOKE TEMP ON DATABASE postgres FROM PUBLIC;
GRANT SELECT ON sales TO dm_reader;
