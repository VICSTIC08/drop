import { type FormEvent, useEffect, useState } from "react";
import { ApiError, createDrop, type Drop, listDrops, type NewDrop } from "./api";
import { StockBoard } from "./StockBoard";

export function Home() {
  const [drops, setDrops] = useState<Drop[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listDrops()
      .then(setDrops)
      .catch(() => setError("Could not reach the server."));
  }, []);

  return (
    <>
      <section className="intro">
        <h1>Limited stock, sold exactly once.</h1>
        <p>
          Every drop has a fixed number of units. However many people click at the same
          moment, each unit goes to one buyer and nobody is charged twice.
        </p>
      </section>

      <section>
        <h2>Open drops</h2>
        {error && <p className="notice bad">{error}</p>}
        {drops === null && !error && <p className="muted">Loading…</p>}
        {drops?.length === 0 && <p className="muted">No drops yet. Create one below.</p>}
        <ul className="drop-list">
          {drops?.map((drop) => (
            <li key={drop.id}>
              <a href={`/?drop=${drop.id}`}>
                <span className="drop-name">{drop.name}</span>
                <StockBoard available={drop.available} total={drop.total_units} compact />
                <span className="drop-meta">
                  {drop.available === 0
                    ? "Sold out"
                    : `${drop.available} of ${drop.total_units} left`}
                  {drop.admit_per_second !== null && <span className="tag">waiting room</span>}
                </span>
              </a>
            </li>
          ))}
        </ul>
      </section>
      <CreateDrop />
    </>
  );
}

function CreateDrop() {
  const [name, setName] = useState("Friday drop");
  const [units, setUnits] = useState(100);
  const [waitingRoom, setWaitingRoom] = useState(true);
  const [rate, setRate] = useState(20);
  const [mode, setMode] = useState<"fifo" | "lottery">("fifo");
  const [startsIn, setStartsIn] = useState(60);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const drop: NewDrop = {
      name,
      total_units: units,
      strategy: "unit_rows",
      hold_seconds: 120,
    };
    if (waitingRoom) {
      drop.admit_per_second = rate;
      drop.queue_mode = mode;
    }
    if (startsIn > 0) {
      drop.starts_at = new Date(Date.now() + startsIn * 1000).toISOString();
    }
    try {
      const created = await createDrop(drop, token);
      window.location.href = `/?drop=${created.id}`;
    } catch (problem) {
      const needsToken = problem instanceof ApiError && problem.status === 401;
      setError(needsToken ? "This server needs the admin token." : "Could not create the drop.");
      setBusy(false);
    }
  }

  return (
    <details className="create">
      <summary>Create a drop</summary>
      <form className="form" onSubmit={submit}>
        <label>
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
        </label>
        <label>
          Units
          <input
            type="number"
            min={1}
            max={100000}
            value={units}
            onChange={(e) => setUnits(Number(e.target.value))}
          />
        </label>
        <label>
          Opens in (seconds)
          <input
            type="number"
            min={0}
            max={86400}
            value={startsIn}
            onChange={(e) => setStartsIn(Number(e.target.value))}
          />
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={waitingRoom}
            onChange={(e) => setWaitingRoom(e.target.checked)}
          />
          Waiting room
        </label>
        {waitingRoom && (
          <>
            <label>
              Let in per second
              <input
                type="number"
                min={1}
                max={100000}
                value={rate}
                onChange={(e) => setRate(Number(e.target.value))}
              />
            </label>
            <label>
              Order
              <select value={mode} onChange={(e) => setMode(e.target.value as "fifo" | "lottery")}>
                <option value="fifo">First come, first served</option>
                <option value="lottery">Lottery</option>
              </select>
            </label>
          </>
        )}
        <label>
          Admin token (only if the server asks for one)
          <input type="password" value={token} onChange={(e) => setToken(e.target.value)} />
        </label>
        {error && <p className="notice bad">{error}</p>}
        <button className="primary" disabled={busy}>
          {busy ? "Creating…" : "Create drop"}
        </button>
      </form>
    </details>
  );
}
