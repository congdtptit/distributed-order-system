ALTER TABLE inventory_orders
  ADD COLUMN handled_by TEXT,
  ADD COLUMN decided_at TIMESTAMPTZ;
