CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE invoices (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers (id),
  due_on TEXT NOT NULL,                -- such as 2026-05-14
  cents INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open', 'paid', 'cancelled'))
);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES invoices (id),
  paid_on TEXT NOT NULL,
  cents INTEGER NOT NULL
);
INSERT INTO customers VALUES (1, 'Alder Dental'), (2, 'Birch Bakery'), (5, 'Elm Electric'), (6, 'Fir Films');
INSERT INTO invoices VALUES
  (11, 1, '2026-05-30', 70000, 'open'), (12, 1, '2026-05-31', 50000, 'open'), (13, 2, '2026-02-11', 81025, 'open'),
  (14, 2, '2026-04-01', 10000, 'open'), (15, 5, '2026-01-20', 250000, 'open'), (16, 6, '2026-04-04', 40000, 'paid');
INSERT INTO payments VALUES
  (11, 13, '2026-03-01', 1025), (12, 13, '2026-04-01', 40000), (13, 15, '2026-02-20', 100000), (14, 16, '2026-04-04', 40000);
