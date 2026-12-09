-- M8a.1: one open print job per tenant/order/type/role (#printing reliability)
--
-- Before the partial unique index is created, existing duplicate *open* jobs are
-- cancelled: for each (tenant_id, order_id, job_type, printer_role) group the
-- oldest pending/claimed row is kept and the rest are marked cancelled. Terminal
-- jobs (done/failed/cancelled) and jobs without an order_id (test prints) are
-- outside the index, so reprints stay possible.
UPDATE print_job AS victim
SET status = 'cancelled',
    completed_at = NOW(),
    error_message = 'Superseded by duplicate open job cleanup (M8a.1)'
FROM (
    SELECT id,
           ROW_NUMBER() OVER (
               PARTITION BY tenant_id, order_id, job_type, printer_role
               ORDER BY created_at ASC, id ASC
           ) AS rn
    FROM print_job
    WHERE status IN ('pending', 'claimed')
      AND order_id IS NOT NULL
) AS ranked
WHERE victim.id = ranked.id
  AND ranked.rn > 1;

CREATE UNIQUE INDEX IF NOT EXISTS uq_print_job_open_order_role
    ON print_job (tenant_id, order_id, job_type, printer_role)
    WHERE status IN ('pending', 'claimed') AND order_id IS NOT NULL;
