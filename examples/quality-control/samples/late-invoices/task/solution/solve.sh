#!/bin/sh
cat > /app/answer.sql <<'SQL'
SELECT c.name, SUM(i.cents - COALESCE((SELECT SUM(p.cents) FROM payments p WHERE p.invoice_id = i.id), 0)) / 100.0
FROM invoices i JOIN customers c ON c.id = i.customer_id
WHERE i.status = 'open' AND i.due_on < DATE('2026-06-30', '-30 days')
GROUP BY c.id
HAVING SUM(i.cents - COALESCE((SELECT SUM(p.cents) FROM payments p WHERE p.invoice_id = i.id), 0)) > 0
ORDER BY 2 DESC
SQL
