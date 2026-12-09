-- BT-5: strength snapshot on an existing ideal_predictions table.
-- Run in the Supabase SQL Editor (anon cannot DDL).
-- Does not drop the table and does not touch old rows.

ALTER TABLE ideal_predictions
  ADD COLUMN IF NOT EXISTS calculation_snapshot jsonb;
