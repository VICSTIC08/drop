-- The live demo on the home page runs whole sales on the real server. Its drops
-- are marked so they stay out of the normal list, and their payment jobs go to
-- their own queue, worked by the demo's own workers. A visitor who switches on
-- payment failures therefore never touches a real order.
ALTER TABLE drops ADD COLUMN demo boolean NOT NULL DEFAULT false;

ALTER TABLE jobs ADD COLUMN queue text NOT NULL DEFAULT 'default';

-- Workers now look for the next job within one queue.
DROP INDEX jobs_live_idx;
CREATE INDEX jobs_live_idx ON jobs (queue, run_at) WHERE status IN ('queued', 'running');
