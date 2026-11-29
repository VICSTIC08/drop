-- Waiting room settings, per drop. A drop with admit_per_second = NULL has no
-- waiting room and behaves exactly as before.
--
-- admit_per_second: how many waiting buyers are let through to the reservation
--                   endpoint each second.
-- admit_seconds:    how long a buyer's turn lasts once they are let through.
-- queue_mode:       'fifo' serves buyers in the order they arrived;
--                   'lottery' gives every buyer a random place in line.
--
-- starts_at: when the sale opens. Before it, nobody can reserve, but buyers can
--            already line up in the waiting room. NULL means open from the start.
ALTER TABLE drops
    ADD COLUMN starts_at timestamptz,
    ADD COLUMN admit_per_second integer CHECK (admit_per_second > 0),
    ADD COLUMN admit_seconds integer NOT NULL DEFAULT 60 CHECK (admit_seconds > 0),
    ADD COLUMN queue_mode text NOT NULL DEFAULT 'fifo' CHECK (queue_mode IN ('fifo', 'lottery'));
