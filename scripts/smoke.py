"""Check that a running copy of drop works end to end, from the outside.

It creates a small drop, reserves a unit, checks out with an idempotency key,
repeats the checkout to confirm the same order comes back, and waits for the
worker to mark the order paid.

Usage: uv run python scripts/smoke.py http://localhost:8000
"""

import os
import sys
import time
from uuid import uuid4

import httpx


def main() -> None:
    base_url = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
    with httpx.Client(base_url=base_url, timeout=15) as client:
        client.get("/healthz").raise_for_status()
        print("healthy")

        page = client.get("/")
        if page.status_code == 200 and "text/html" in page.headers.get("content-type", ""):
            print("web page is served")
        else:
            print("no web page here (fine when the API runs without a built page)")

        token = os.environ.get("ADMIN_TOKEN")
        drop = client.post(
            "/drops",
            json={"name": "smoke test", "total_units": 1, "strategy": "unit_rows"},
            headers={"X-Admin-Token": token} if token else {},
        )
        drop.raise_for_status()
        drop_id = drop.json()["id"]

        buyer = {"X-User-Id": str(uuid4()), "Idempotency-Key": str(uuid4())}
        hold = client.post(f"/drops/{drop_id}/reservations", headers=buyer)
        assert hold.status_code == 201, hold.text
        print("reserved the only unit")

        late = client.post(f"/drops/{drop_id}/reservations", headers={"X-User-Id": str(uuid4())})
        assert late.status_code == 409, late.text
        print("second buyer correctly told: sold out")

        path = f"/reservations/{hold.json()['hold_id']}/checkout"
        first = client.post(path, headers=buyer)
        again = client.post(path, headers=buyer)
        assert first.status_code == 202 and again.status_code == 202, (first.text, again.text)
        assert first.json()["id"] == again.json()["id"]
        order_id = first.json()["id"]
        print("checked out; the retry returned the same order")

        deadline = time.monotonic() + 30
        status = "pending"
        while status == "pending" and time.monotonic() < deadline:
            time.sleep(0.2)
            status = client.get(f"/orders/{order_id}").json()["status"]
        assert status == "paid", f"order is still {status}: is the worker running?"
        print("worker paid the order")
    print("\nsmoke test passed")


if __name__ == "__main__":
    main()
