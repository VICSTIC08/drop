from conftest import user_headers

DROP = {"name": "guarded", "total_units": 1, "strategy": "unit_rows"}


async def test_listing_shows_newest_first_with_live_stock(client, make_drop):
    first = await make_drop(total_units=2, strategy="redis_counter")
    second = await make_drop(total_units=5, strategy="unit_rows")
    await client.post(f"/drops/{first['id']}/reservations", headers=user_headers())
    listed = (await client.get("/drops")).json()
    assert [drop["id"] for drop in listed] == [second["id"], first["id"]]
    assert [drop["available"] for drop in listed] == [5, 1]


async def test_without_a_token_configured_anyone_can_create(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert (await client.post("/drops", json=DROP)).status_code == 201


async def test_with_a_token_configured_creating_needs_it(client, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    assert (await client.post("/drops", json=DROP)).status_code == 401
    wrong = await client.post("/drops", json=DROP, headers={"X-Admin-Token": "nope"})
    assert wrong.status_code == 401
    right = await client.post("/drops", json=DROP, headers={"X-Admin-Token": "s3cret"})
    assert right.status_code == 201
    assert (await client.get("/admin/dead-jobs")).status_code == 401


async def test_buying_never_needs_the_token(client, make_drop, monkeypatch):
    drop = await make_drop(strategy="unit_rows")
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    assert (await client.get(f"/drops/{drop['id']}")).status_code == 200
    hold = await client.post(f"/drops/{drop['id']}/reservations", headers=user_headers())
    assert hold.status_code == 201
