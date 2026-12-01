import { useCallback, useEffect, useRef, useState } from "react";
import { DotGrid, roundRect } from "./DotGrid";
import {
  type DemoEvent,
  Replay,
  type Run,
  buyerLook,
  seconds,
  story,
  unitLook,
} from "./replay";
import { STRATEGIES, highlight, sourceUrl, strategyTitle } from "./strategies";
import "./demo.css";

type StateAnswer = { run: Run | null; events: DemoEvent[]; next: number };

type HistoryItem = {
  id: string;
  at: string;
  strategy: string;
  waiting_room: boolean;
  payment_failures: boolean;
  worker_crash: boolean;
  sold: number;
  oversold: number;
  reserve_seconds: number;
  p99_ms: number | null;
  paid: number;
  rules_passed: number;
};

type Options = { waiting_room: boolean; payment_failures: boolean; worker_crash: boolean };

const RULE_NAMES = [
  "No oversell",
  "One unit per buyer",
  "Held plus left equals stock",
  "One order per checked-out hold",
  "One charge per paid order",
  "No unpaid order without a job",
];

const PHASES = [
  { name: "line", label: "Line up" },
  { name: "reserve", label: "Reserve" },
  { name: "checkout", label: "Check out" },
  { name: "pay", label: "Pay" },
  { name: "verify", label: "Check rules" },
];

const COLOR = {
  empty: "#eceef2",
  held: "#aebff5",
  ordered: "#6f8cec",
  paid: "#2346d8",
  extraHeld: "#f3a497",
  extraPaid: "#d83a2a",
  returned: "#d83a2a",
  amber: "#e89a0c",
  waiting: "#d6dae2",
  inLine: "#aab2c0",
  soldOut: "#eceef2",
};

async function getJson<T>(url: string): Promise<T> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url} answered ${response.status}`);
  return response.json() as Promise<T>;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export function DemoPage() {
  const replay = useRef(new Replay());
  const [run, setRun] = useState<Run | null>(null);
  const [ready, setReady] = useState(false);
  const [, setVersion] = useState(0);
  const time = useRef(0);
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [live, setLive] = useState(false);
  const liveRef = useRef(false);
  const [speed, setSpeed] = useState(1);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [choice, setChoice] = useState("unit_rows");
  const [options, setOptions] = useState<Options>({
    waiting_room: false,
    payment_failures: false,
    worker_crash: false,
  });
  const [message, setMessage] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [hover, setHover] = useState<{ number: number; x: number; y: number } | null>(null);
  const following = useRef(0);
  const runId = useRef<string | null>(null);

  // The controls show the settings of the sale on screen, so the code matches it.
  const pickLike = (shown: Run) => {
    setChoice(shown.strategy);
    setOptions({
      waiting_room: shown.waiting_room,
      payment_failures: shown.payment_failures,
      worker_crash: shown.worker_crash,
    });
  };

  const setLiveBoth = (value: boolean) => {
    liveRef.current = value;
    setLive(value);
  };

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await getJson<HistoryItem[]>("/demo/history"));
    } catch {
      /* the table simply stays as it was */
    }
  }, []);

  const show = useCallback((answer: StateAnswer) => {
    following.current += 1;
    const fresh = new Replay();
    fresh.add(answer.events);
    replay.current = fresh;
    runId.current = answer.run?.id ?? null;
    setRun(answer.run);
    if (answer.run) pickLike(answer.run);
    setLiveBoth(false);
    setPlaying(false);
    time.current = fresh.end;
    setT(fresh.end);
    setVersion((v) => v + 1);
  }, []);

  const follow = useCallback(
    async (id: string) => {
      const token = ++following.current;
      replay.current = new Replay();
      runId.current = id;
      time.current = 0;
      setT(0);
      setLiveBoth(true);
      setPlaying(true);
      let since = 0;
      try {
        while (following.current === token) {
          const answer = await getJson<StateAnswer>(`/demo/state?run=${id}&since=${since}`);
          if (following.current !== token || !answer.run) return;
          if (since === 0) pickLike(answer.run);
          replay.current.add(answer.events);
          since = answer.next;
          setRun(answer.run);
          setVersion((v) => v + 1);
          if (answer.run.status !== "running") break;
          await sleep(300);
        }
      } catch {
        setMessage("Lost contact with the server. Reload the page to try again.");
      }
      if (following.current === token) {
        setLiveBoth(false);
        loadHistory();
      }
    },
    [loadHistory],
  );

  // First visit: show the newest sale, live if it is still running.
  useEffect(() => {
    (async () => {
      try {
        const answer = await getJson<StateAnswer>("/demo/state");
        if (answer.run?.status === "running") follow(answer.run.id);
        else if (answer.run) show(answer);
      } catch {
        setMessage("The demo is not answering right now.");
      }
      setReady(true);
      loadHistory();
    })();
  }, [follow, show, loadHistory]);

  // While idle, notice when someone else starts a sale, so everyone sees it.
  useEffect(() => {
    const timer = setInterval(async () => {
      if (liveRef.current) return;
      try {
        const answer = await getJson<StateAnswer>("/demo/state?since=1000000000");
        if (answer.run?.status === "running" && answer.run.id !== runId.current) {
          follow(answer.run.id);
        }
      } catch {
        /* try again on the next tick */
      }
    }, 4000);
    return () => clearInterval(timer);
  }, [follow]);

  // The playhead. Live, it chases the newest event; afterwards it plays to the end.
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    let last = performance.now();
    const tick = (now: number) => {
      const end = replay.current.end;
      let next = time.current + (now - last) * speed;
      last = now;
      if (liveRef.current) {
        if (end - next > 1500) next = end - 300;
        next = Math.min(next, end);
      } else if (next >= end) {
        next = end;
        setPlaying(false);
      }
      time.current = next;
      setT(next);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed]);

  async function start() {
    setStarting(true);
    setMessage(null);
    try {
      const response = await fetch("/demo/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ strategy: choice, ...options }),
      });
      if (response.status === 202) {
        const { id } = await response.json();
        follow(id);
      } else if (response.status === 409) {
        setMessage("Another visitor's sale is running. You are watching it.");
        const answer = await getJson<StateAnswer>("/demo/state?since=1000000000");
        if (answer.run) follow(answer.run.id);
      } else if (response.status === 429) {
        setMessage("Wait a few seconds before starting another sale.");
      } else {
        setMessage(`The server did not start the sale (${response.status}).`);
      }
    } catch {
      setMessage("Could not reach the server.");
    }
    setStarting(false);
  }

  async function openPast(id: string) {
    try {
      show(await getJson<StateAnswer>(`/demo/state?run=${id}`));
    } catch {
      setMessage("That sale is too old to replay.");
    }
  }

  function replayFromStart() {
    time.current = 0;
    setT(0);
    setPlaying(true);
  }

  function scrub(value: number) {
    setPlaying(false);
    time.current = value;
    setT(value);
  }

  const r = replay.current;
  const units = run?.units ?? 100;
  const buyersCount = run?.buyers ?? 1000;
  const waitingRoom = run?.waiting_room ?? false;
  const zero = r.zero();
  const phase = run ? r.phaseAt(t) : "none";
  const finished = run !== null && run.status !== "running" && !live && t >= r.end - 1;
  const sold = r.at("h", t);
  // Units sold beyond stock appear as they are sold, so a replay does not give away the end.
  const extra = Math.max(0, sold - units);
  const gauge = r.lastGauge(t);
  const summary = finished ? run?.summary : null;
  const selected = STRATEGIES.find((strategy) => strategy.name === choice) ?? STRATEGIES[0];

  const drawUnit = (
    ctx: CanvasRenderingContext2D,
    slot: number,
    x: number,
    y: number,
    size: number,
  ) => {
    const unit = unitLook(r, slot, units, t);
    const radius = Math.max(1.5, size * 0.14);
    ctx.fillStyle = COLOR.empty;
    roundRect(ctx, x, y, size, size, radius);
    ctx.fill();
    if (unit.look === "empty") return;
    if (unit.look === "returned") {
      ctx.strokeStyle = COLOR.returned;
      ctx.lineWidth = 1.5;
      roundRect(ctx, x + 0.75, y + 0.75, size - 1.5, size - 1.5, radius);
      ctx.stroke();
      return;
    }
    const pop = Math.min(1, unit.age / 180);
    const scale = 0.5 + 0.5 * (1 - (1 - pop) ** 3);
    const s = size * scale;
    const offset = (size - s) / 2;
    ctx.fillStyle = {
      held: COLOR.held,
      ordered: COLOR.ordered,
      paid: COLOR.paid,
      "extra-held": COLOR.extraHeld,
      "extra-paid": COLOR.extraPaid,
    }[unit.look];
    roundRect(ctx, x + offset, y + offset, s, s, radius * scale);
    ctx.fill();
    const scarred =
      unit.buyer !== null &&
      ((unit.buyer.stopped !== undefined && unit.buyer.stopped <= t) ||
        unit.buyer.errors.some((error) => error.t <= t));
    if (scarred && size > 12 && !unit.flash && !unit.stopped) {
      ctx.fillStyle = COLOR.amber;
      ctx.beginPath();
      ctx.arc(x + size - size * 0.2, y + size * 0.2, size * 0.09, 0, Math.PI * 2);
      ctx.fill();
    }
    if (unit.flash || unit.stopped) {
      const width = size > 12 ? 2.5 : 1.5;
      ctx.strokeStyle = COLOR.amber;
      ctx.lineWidth = width;
      roundRect(ctx, x + width / 2, y + width / 2, size - width, size - width, radius);
      ctx.stroke();
    }
    if (hover && unit.buyer?.number === hover.number && size > 12) {
      ctx.strokeStyle = "#15171c";
      ctx.lineWidth = 2;
      roundRect(ctx, x - 1, y - 1, size + 2, size + 2, radius + 1);
      ctx.stroke();
    }
  };

  const drawBuyer = (
    ctx: CanvasRenderingContext2D,
    index: number,
    x: number,
    y: number,
    size: number,
  ) => {
    const look = buyerLook(r, index + 1, units, waitingRoom, t);
    const radius = size / 2;
    ctx.beginPath();
    ctx.arc(x + radius, y + radius, look === "sold-out" ? radius * 0.55 : radius, 0, Math.PI * 2);
    if (look === "let-in") {
      ctx.strokeStyle = COLOR.paid;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      return;
    }
    ctx.fillStyle = {
      waiting: COLOR.waiting,
      "in-line": COLOR.inLine,
      won: COLOR.paid,
      "won-extra": COLOR.extraPaid,
      "sold-out": COLOR.inLine,
    }[look];
    ctx.fill();
    if (hover?.number === index + 1) {
      ctx.strokeStyle = "#15171c";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  };

  const hoverUnit = (slot: number | null, x: number, y: number) => {
    const number = slot === null ? undefined : r.slots[slot];
    const buyer = number === undefined ? undefined : r.buyers.get(number);
    setHover(number !== undefined && buyer?.held !== undefined && buyer.held <= t ? { number, x, y } : null);
  };
  const hoverBuyer = (index: number | null, x: number, y: number) =>
    setHover(index === null ? null : { number: index + 1, x, y });

  const hovered = hover ? r.buyers.get(hover.number) : undefined;

  return (
    <div className="demo">
      <section className="demo-intro">
        <h1>Flash-sale backend</h1>
        <p>
          Start a sale and {buyersCount.toLocaleString()} simulated buyers try to reserve {units}{" "}
          units on this server, {run?.at_a_time ?? 200} requests at a time. The winners check out,
          a payment worker charges them, and then the database is checked against six rules. First
          choose how a unit gets reserved.
        </p>
      </section>

      <div className="demo-layout">
        <aside className="controls">
          <fieldset className="strategies">
            <legend>How a unit is reserved</legend>
            {STRATEGIES.map((strategy) => (
              <label key={strategy.name} className={strategy.name === choice ? "picked" : ""}>
                <input
                  type="radio"
                  name="strategy"
                  value={strategy.name}
                  checked={strategy.name === choice}
                  onChange={() => setChoice(strategy.name)}
                />
                <span className="strategy-title">{strategy.title}</span>
                <span className="strategy-name">{strategy.name}</span>
              </label>
            ))}
          </fieldset>

          <div className="explain">
            <p>{selected.summary}</p>
            <pre className="code">
              <code>
                {highlight(selected.code, selected.language).map((part, index) => (
                  <span key={index} className={part.kind === "plain" ? undefined : part.kind}>
                    {part.text}
                  </span>
                ))}
              </code>
            </pre>
            <a className="source" href={sourceUrl(selected)}>
              {selected.file} on GitHub
            </a>
          </div>

          <fieldset className="options">
            <legend>Options</legend>
            <Toggle
              checked={options.waiting_room}
              onChange={(value) => setOptions({ ...options, waiting_room: value })}
              title="Waiting room"
              note="Buyers line up first and are let in 100 a second."
            />
            <Toggle
              checked={options.payment_failures}
              onChange={(value) => setOptions({ ...options, payment_failures: value })}
              title="Payment failures"
              note="30% of payment calls fail. Half of those take the money first."
            />
            <Toggle
              checked={options.worker_crash}
              onChange={(value) => setOptions({ ...options, worker_crash: value })}
              title="Stop a worker mid-payment"
              note="One worker stops right after charging, before marking the order paid."
            />
          </fieldset>

          <button className="start" onClick={start} disabled={starting || live}>
            {live ? "Sale running" : starting ? "Starting" : "Start the sale"}
          </button>
          {message && <p className="message">{message}</p>}
        </aside>

        <section className="stage" aria-live="polite">
          <header className="stage-head">
            <div>
              <h2>{run ? strategyTitle(run.strategy) : "No sale yet"}</h2>
              {run && (
                <p className="run-options">
                  {[
                    run.waiting_room && "waiting room",
                    run.payment_failures && "payment failures",
                    run.worker_crash && "a worker stops",
                  ]
                    .filter(Boolean)
                    .join(", ") || "no options"}
                </p>
              )}
            </div>
            <ol className="phases">
              {PHASES.filter((step) => step.name !== "line" || waitingRoom).map((step) => {
                const order = PHASES.findIndex((p) => p.name === step.name);
                const current = PHASES.findIndex((p) => p.name === phase);
                const state =
                  phase === "done" || (current >= 0 && order < current)
                    ? "done"
                    : step.name === phase
                      ? "now"
                      : "later";
                return (
                  <li key={step.name} className={state}>
                    {step.label}
                  </li>
                );
              })}
            </ol>
          </header>

          {run?.status === "error" && finished && (
            <p className="message">The sale stopped early: {run.error}</p>
          )}

          <div className="stage-body">
            <div className="units">
              <DotGrid
                count={units}
                cols={10}
                maxCell={40}
                gapRatio={0.16}
                draw={drawUnit}
                onHover={hoverUnit}
                label={`${Math.min(sold, units)} of ${units} units taken`}
              />
              {extra > 0 && (
                <div className="overflow">
                  <p>
                    Sold beyond the {units} units: <strong>{extra}</strong>
                  </p>
                  <DotGrid
                    count={extra}
                    cell={7}
                    gapRatio={0.3}
                    draw={(ctx, index, x, y, size) => drawUnit(ctx, units + index, x, y, size)}
                    onHover={(index, x, y) => hoverUnit(index === null ? null : units + index, x, y)}
                    label={`${extra} units sold that do not exist`}
                  />
                </div>
              )}
              <ul className="legend">
                <li><i style={{ background: COLOR.held }} />Held</li>
                <li><i style={{ background: COLOR.ordered }} />Ordered</li>
                <li><i style={{ background: COLOR.paid }} />Paid</li>
                <li><i style={{ background: COLOR.extraPaid }} />Beyond stock</li>
                <li><i className="ring" />Payment trouble</li>
                <li><i className="dot" />Had trouble, then paid</li>
              </ul>
            </div>

            <div className="readout">
              <p className={sold > units ? "sold over" : "sold"}>
                <span className="sold-number">{sold.toLocaleString()}</span>
                <span className="sold-label">of {units} units sold</span>
              </p>
              <dl>
                <Stat label="Told sold out" value={r.at("s", t)} />
                <Stat label="Requests in flight" value={gauge?.a ?? 0} />
                {waitingRoom && <Stat label="Still in line" value={gauge?.b ?? 0} />}
                {waitingRoom && <Stat label="Let in" value={r.at("w", t)} />}
                <Stat
                  label="Requests per second"
                  value={summary ? summary.requests_per_second : null}
                />
                <Stat label="p50 reserve time" value={summary?.p50_ms ?? null} unit="ms" />
                <Stat label="p99 reserve time" value={summary?.p99_ms ?? null} unit="ms" />
              </dl>
              {summary && (
                <p className="fine">
                  Times are measured inside the server, from request in to answer out.
                </p>
              )}
            </div>
          </div>

          <div className="player">
            <button
              className="play"
              onClick={() => (playing ? setPlaying(false) : t >= r.end - 1 ? replayFromStart() : setPlaying(true))}
              disabled={live || !run}
            >
              {playing && !live ? "Pause" : t >= r.end - 1 ? "Replay" : "Play"}
            </button>
            <div className="speeds" role="group" aria-label="Playback speed">
              {[0.25, 0.5, 1].map((value) => (
                <button
                  key={value}
                  className={speed === value ? "on" : undefined}
                  onClick={() => setSpeed(value)}
                  disabled={live}
                >
                  {value === 1 ? "1×" : value === 0.5 ? "½×" : "¼×"}
                </button>
              ))}
            </div>
            <input
              type="range"
              min={0}
              max={Math.max(1, r.end)}
              step={1}
              value={Math.min(t, r.end)}
              onChange={(event) => scrub(Number(event.target.value))}
              disabled={live || !run}
              aria-label="Time in the sale"
            />
            <span className="clock">
              {live && <span className="live">Live</span>}
              {t < zero ? "lining up" : seconds(t - zero)}
            </span>
          </div>
        </section>
      </div>

      <div className="panels">
        <section className="panel buyers">
          <h2>Buyers</h2>
          <p className="fine">
            {waitingRoom
              ? "One dot per buyer, in the order they joined the line."
              : "One dot per buyer, in the order their requests were sent."}{" "}
            Blue got a unit{extra > 0 ? ", red got one that does not exist" : ""}.
          </p>
          <DotGrid
            count={buyersCount}
            cols={40}
            maxCell={11}
            gapRatio={0.4}
            draw={drawBuyer}
            onHover={hoverBuyer}
            label="Buyers and who got a unit"
          />
          <Flight replay={r} t={t} max={run?.at_a_time ?? 200} waitingRoom={waitingRoom} />
        </section>

        <section className="panel">
          <h2>Checkout and payment</h2>
          <dl className="ledger">
            <Stat label="Checkout requests (each winner clicks Pay twice)" value={2 * r.at("o", t)} />
            <Stat label="Orders created" value={r.at("o", t)} />
            <Stat label="Payment calls that failed" value={r.at("u", t) + r.at("T", t)} />
            <Stat label="of which took the money first" value={r.at("T", t)} sub />
            <Stat label="Retries recognised as already charged" value={r.at("x", t)} />
            <Stat
              label="Payment workers running"
              value={run ? `${r.workersAt(t) ?? run.workers} of ${run.workers}` : null}
            />
            <Stat
              label="Worker stopped after charging"
              value={
                r.at("k", t) > 0
                  ? `buyer ${[...r.buyers.values()].find((b) => b.stopped !== undefined)?.number ?? "?"}`
                  : run?.worker_crash
                    ? "not yet"
                    : "off"
              }
            />
            <Stat label="Paid" value={r.at("p", t)} />
            <Stat label="Gave up, unit returned" value={r.at("f", t)} />
            <Stat label="Charges at the provider" value={summary ? summary.charges : null} />
            <Stat label="Double charges" value={summary ? summary.double_charges : null} />
          </dl>
        </section>

        <section className="panel">
          <h2>Rules checked on the database</h2>
          <ul className="rules">
            {RULE_NAMES.map((name, index) => {
              const rule = finished ? run?.rules?.[index] : undefined;
              return (
                <li key={name} className={rule ? (rule.ok ? "ok" : "broken") : "pending"}>
                  <span className="mark" aria-hidden="true">
                    {rule ? (rule.ok ? "✓" : "✗") : ""}
                  </span>
                  <span>
                    {name}
                    {rule && !rule.ok && <span className="detail">{rule.detail}</span>}
                  </span>
                </li>
              );
            })}
          </ul>
          <p className="fine">
            The same checks that run after every test.{" "}
            <a href="https://github.com/VICSTIC08/drop/blob/main/src/drop/verify.py">verify.py</a>
          </p>
        </section>
      </div>

      <section className="history">
        <h2>Recent sales</h2>
        {history.length === 0 && ready && <p className="fine">None yet.</p>}
        {history.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Strategy</th>
                  <th>Options</th>
                  <th className="num">Sold</th>
                  <th className="num">Paid</th>
                  <th className="num">p99</th>
                  <th className="num">Rules</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {history.map((item) => (
                  <tr key={item.id} className={item.id === run?.id ? "current" : undefined}>
                    <td>{ago(item.at)}</td>
                    <td>{strategyTitle(item.strategy)}</td>
                    <td className="muted">
                      {[
                        item.waiting_room && "waiting room",
                        item.payment_failures && "failures",
                        item.worker_crash && "worker stop",
                      ]
                        .filter(Boolean)
                        .join(", ") || "none"}
                    </td>
                    <td className={item.oversold ? "num bad" : "num"}>{item.sold}</td>
                    <td className="num">{item.paid}</td>
                    <td className="num">{item.p99_ms === null ? "" : `${Math.round(item.p99_ms)} ms`}</td>
                    <td className={item.rules_passed < 6 ? "num bad" : "num"}>
                      {item.rules_passed} of 6
                    </td>
                    <td>
                      <button className="link" onClick={() => openPast(item.id)}>
                        Replay
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {hover && hovered && (
        <div
          className="card"
          style={{
            left: Math.min(hover.x + 14, window.innerWidth - 300),
            top: hover.y + 14,
          }}
        >
          <strong>Buyer {hover.number}</strong>
          <ul>
            {story(r, hovered, units, t).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Toggle(props: {
  checked: boolean;
  onChange: (value: boolean) => void;
  title: string;
  note: string;
}) {
  return (
    <label className="toggle">
      <input
        type="checkbox"
        checked={props.checked}
        onChange={(event) => props.onChange(event.target.checked)}
      />
      <span className="switch" aria-hidden="true" />
      <span>
        <span className="toggle-title">{props.title}</span>
        <span className="toggle-note">{props.note}</span>
      </span>
    </label>
  );
}

function Stat(props: {
  label: string;
  value: number | string | null;
  unit?: string;
  sub?: boolean;
}) {
  const value =
    props.value === null
      ? "–"
      : typeof props.value === "number"
        ? `${props.value.toLocaleString()}${props.unit ? ` ${props.unit}` : ""}`
        : props.value;
  return (
    <div className={props.sub ? "stat sub" : "stat"}>
      <dt>{props.label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** Requests in flight (and, with a waiting room, buyers in line) over time. */
function Flight(props: { replay: Replay; t: number; max: number; waitingRoom: boolean }) {
  const { replay, t, max, waitingRoom } = props;
  const width = 600;
  const height = 64;
  const end = Math.max(replay.end, 1);
  const points = replay.gauges.filter((point) => point.t <= t);
  const lineMax = Math.max(1, ...replay.gauges.map((point) => point.b));
  const path = (pick: (point: { a: number; b: number }) => number, top: number) =>
    points
      .map((point, index) => {
        const x = (point.t / end) * width;
        const y = height - (Math.min(pick(point), top) / top) * (height - 4) - 2;
        return `${index === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
  return (
    <figure className="flight">
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img"
        aria-label="Requests in flight over time">
        <line x1="0" x2={width} y1={height - 2} y2={height - 2} className="axis" />
        {waitingRoom && <path d={path((p) => p.b, lineMax)} className="in-line" />}
        <path d={path((p) => p.a, max)} className="in-flight" />
      </svg>
      <figcaption>
        <span className="key flight-key" /> Reservation requests in flight (top is {max})
        {waitingRoom && (
          <>
            <span className="key line-key" /> Buyers in line
          </>
        )}
      </figcaption>
    </figure>
  );
}

function ago(when: string): string {
  const minutes = Math.round((Date.now() - new Date(when).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}
