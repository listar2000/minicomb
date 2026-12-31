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
INSERT INTO customers VALUES (1, 'Alder Dental'), (2, 'Birch Bakery'), (3, 'Cedar Cycles'), (4, 'Dogwood Studio');
INSERT INTO invoices VALUES
  (1, 1, '2026-04-10', 120000, 'open'), (2, 1, '2026-06-20', 80000, 'open'), (3, 2, '2026-05-02', 45050, 'open'),
  (4, 2, '2026-03-15', 30000, 'paid'), (5, 3, '2026-06-05', 99900, 'open'), (6, 4, '2026-05-20', 62000, 'open'),
  (7, 4, '2026-06-25', 15000, 'cancelled');
INSERT INTO payments VALUES
  (1, 1, '2026-05-01', 20000), (2, 1, '2026-06-01', 30000), (3, 4, '2026-03-14', 30000), (4, 6, '2026-06-02', 2000);
