import os

DEFAULT_DATABASE_URL = "postgresql://drop:drop@localhost:5432/drop"
DEFAULT_REDIS_URL = "redis://localhost:6379/0"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def redis_url() -> str:
    return os.environ.get("REDIS_URL", DEFAULT_REDIS_URL)


def sweep_interval_seconds() -> float:
    """How often the app looks for expired holds. 0 turns the background sweeper off."""
    return float(os.environ.get("SWEEP_INTERVAL_SECONDS", "1"))


def pool_max_size() -> int:
    return int(os.environ.get("DB_POOL_MAX_SIZE", "10"))


def redis_pool_max_size() -> int:
    return int(os.environ.get("REDIS_POOL_MAX_SIZE", "100"))


def worker_interval_seconds() -> float:
    """How long the background worker sleeps when the queue is empty. 0 turns it off."""
    return float(os.environ.get("WORKER_INTERVAL_SECONDS", "0.2"))


def job_backoff_base_seconds() -> float:
    """The wait before the first retry of a failed job. Later retries wait longer."""
    return float(os.environ.get("JOB_BACKOFF_BASE_SECONDS", "0.5"))


def job_lock_seconds() -> float:
    """How long a worker may hold a job before another worker may take it over."""
    return float(os.environ.get("JOB_LOCK_SECONDS", "30"))


def payment_failure_rates() -> dict[str, float]:
    """Fractions of payment calls the mock provider should fail, by failure type."""
    return {
        "unavailable": float(os.environ.get("PAYMENT_UNAVAILABLE_RATE", "0")),
        "timeout_after_charge": float(os.environ.get("PAYMENT_TIMEOUT_RATE", "0")),
        "decline": float(os.environ.get("PAYMENT_DECLINE_RATE", "0")),
    }


def admin_token() -> str | None:
    """If set, creating drops and reading the dead-letter queue need this token.

    Leave it unset on your own machine. Set it on any server the public can reach.
    """
    return os.environ.get("ADMIN_TOKEN") or None


def web_dir() -> str:
    """Folder with the built web page (web/dist). Served at / when it exists."""
    return os.environ.get("WEB_DIR", "web/dist")
