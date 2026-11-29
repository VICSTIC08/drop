-- Idempotency keys: a client that is unsure whether its checkout went through
-- sends the same key again and gets the same answer, instead of buying twice.
CREATE TABLE idempotency_keys (
    user_id       uuid NOT NULL,
    key           text NOT NULL,
    request_hash  text NOT NULL,
    response_body jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, key)
);

-- The job queue. A job is a piece of work to do later (here: charge a payment).
-- It lives in the same database as the orders, so "order created" and "job
-- queued" are saved in one transaction: both happen or neither does.
CREATE TABLE jobs (
    id           bigserial PRIMARY KEY,
    kind         text NOT NULL,
    payload      jsonb NOT NULL,
    status       text NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'running', 'succeeded', 'dead')
    ),
    attempts     integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
    run_at       timestamptz NOT NULL DEFAULT now(),
    locked_until timestamptz,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Only jobs that still need work, so finding the next one stays fast however
-- many finished jobs pile up.
CREATE INDEX jobs_live_idx ON jobs (run_at) WHERE status IN ('queued', 'running');
CREATE INDEX jobs_order_idx ON jobs ((payload ->> 'order_id'));

-- The mock payment provider's own record of money taken. Treated as an outside
-- system: the app never writes here directly. The primary key is the provider's
-- idempotency key, so the same charge can never be recorded twice.
CREATE TABLE payment_charges (
    idempotency_key text PRIMARY KEY,
    order_id        uuid NOT NULL UNIQUE,
    amount_cents    integer NOT NULL CHECK (amount_cents >= 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);
