import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  checkout,
  type Drop,
  getDrop,
  getOrder,
  joinQueue,
  reserve,
  type Stock,
  watchStock,
} from "./api";
import { clock, money, secondsUntil, useNow } from "./hooks";
import { StockBoard } from "./StockBoard";
import { loadPurchase, type Purchase, savePurchase, userId } from "./storage";

// Where this buyer is in the purchase. Exactly one of these is true at a time,
// and the page shows one panel per step.
type Step =
  | { at: "browsing" }
  | { at: "waiting"; position: number }
  | { at: "admitted"; until: string | null }
  | { at: "holding"; purchase: Purchase }
  | { at: "paying"; purchase: Purchase }
  | { at: "paid" }
  | { at: "payment_failed" }
  | { at: "sold_out" }
  | { at: "hold_expired" };

function stepFromStorage(dropId: string): Step {
  const purchase = loadPurchase(dropId);
  if (!purchase) return { at: "browsing" };
  if (purchase.orderId) return { at: "paying", purchase };
  if (new Date(purchase.expiresAt).getTime() > Date.now()) return { at: "holding", purchase };
  savePurchase(dropId, null);
  return { at: "browsing" };
}

export function DropPage({ dropId }: { dropId: string }) {
  const me = userId();
  const now = useNow();
  const [drop, setDrop] = useState<Drop | null>(null);
  const [missing, setMissing] = useState(false);
  const [stock, setStock] = useState<Stock | null>(null);
  const [live, setLive] = useState(false);
  const [step, setStep] = useState<Step>(() => stepFromStorage(dropId));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    getDrop(dropId)
      .then(setDrop)
      .catch(() => setMissing(true));
    return watchStock(dropId, setStock, setLive);
  }, [dropId]);

  // In the waiting room: ask for our place again, less often the further back we are.
  const position = step.at === "waiting" ? step.position : null;
  const rate = drop?.admit_per_second ?? null;
  useEffect(() => {
    if (position === null || rate === null) return;
    const expectedWaitMs = (position / rate) * 1000;
    const delay = Math.min(Math.max(expectedWaitMs * 0.6, 1000), 5000);
    const timer = setTimeout(async () => {
      try {
        const place = await joinQueue(dropId, me);
        if (place.status === "admitted") setStep({ at: "admitted", until: place.admitted_until });
        else if (place.position !== null) setStep({ at: "waiting", position: place.position });
      } catch {
        // A failed check is not fatal: keep the place we know and try again.
        setStep({ at: "waiting", position });
      }
    }, delay);
    return () => clearTimeout(timer);
  }, [position, rate, dropId, me, step]);

  // After checkout the payment happens in the background: ask until it is settled.
  const orderId = step.at === "paying" ? step.purchase.orderId : undefined;
  useEffect(() => {
    if (!orderId) return;
    let stopped = false;
    const timer = setInterval(async () => {
      try {
        const order = await getOrder(orderId);
        if (stopped || order.status === "pending") return;
        savePurchase(dropId, null);
        setStep({ at: order.status === "paid" ? "paid" : "payment_failed" });
      } catch {
        // Try again on the next tick.
      }
    }, 800);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [orderId, dropId]);

  // A hold is a lease: when its time is up, the unit goes back on sale.
  const holdLeft = step.at === "holding" ? secondsUntil(step.purchase.expiresAt, now) : null;
  useEffect(() => {
    if (holdLeft === 0) {
      savePurchase(dropId, null);
      setStep({ at: "hold_expired" });
    }
  }, [holdLeft, dropId]);

  // One request at a time: a double click must not send two.
  const inFlight = useRef(false);
  const act = useCallback(async (work: () => Promise<void>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setMessage(null);
    try {
      await work();
    } catch (problem) {
      setMessage(problem instanceof ApiError ? explain(problem.reason) : "Could not reach the server.");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }, []);

  const join = () =>
    act(async () => {
      const place = await joinQueue(dropId, me);
      if (place.status === "admitted") setStep({ at: "admitted", until: place.admitted_until });
      else setStep({ at: "waiting", position: place.position ?? 1 });
    });

  const take = () =>
    act(async () => {
      try {
        const hold = await reserve(dropId, me);
        const purchase: Purchase = {
          holdId: hold.hold_id,
          expiresAt: hold.expires_at,
          // Made once and reused on every retry, so paying twice is impossible.
          idempotencyKey: crypto.randomUUID(),
        };
        savePurchase(dropId, purchase);
        setStep({ at: "holding", purchase });
      } catch (problem) {
        if (problem instanceof ApiError && problem.reason === "sold_out") {
          setStep({ at: "sold_out" });
        } else if (problem instanceof ApiError && problem.reason === "not_admitted") {
          setStep({ at: "browsing" });
          throw problem;
        } else {
          throw problem;
        }
      }
    });

  const pay = (purchase: Purchase) =>
    act(async () => {
      const order = await checkout(purchase.holdId, me, purchase.idempotencyKey);
      const next = { ...purchase, orderId: order.id };
      savePurchase(dropId, next);
      setStep({ at: "paying", purchase: next });
    });

  if (missing) return <p className="notice bad">This drop does not exist.</p>;
  if (!drop) return <p className="muted">Loading…</p>;

  const available = stock?.available ?? drop.available;
  const total = stock?.total_units ?? drop.total_units;
  const opensIn = secondsUntil(drop.starts_at, now);
  const gated = drop.admit_per_second !== null;

  const mine = step.at === "holding" || step.at === "paying" || step.at === "paid";

  return (
    <article className="drop">
      <header className="drop-head">
        <h1>{drop.name}</h1>
        <dl className="facts">
          <div>
            <dt>Price</dt>
            <dd>{money(drop.price_cents)}</dd>
          </div>
          <div>
            <dt>Limit</dt>
            <dd>One per person</dd>
          </div>
          <div>
            <dt>Entry</dt>
            <dd>
              {!gated && "Open to everyone at once"}
              {gated && drop.queue_mode === "fifo" && "Waiting room, first come first served"}
              {gated && drop.queue_mode === "lottery" && "Waiting room, random order"}
            </dd>
          </div>
        </dl>
      </header>

      <section className="stock" aria-live="polite">
        <p className="stock-count">
          <span className="stock-number">{available}</span>
          <span className="stock-label">
            of {total} left
            <span className={live ? "pulse on" : "pulse"} title={live ? "Live" : "Reconnecting"} />
          </span>
        </p>
        <StockBoard available={available} total={total} mine={mine} />
      </section>

      <section className="action">
        {opensIn > 0 && <p className="countdown">Opens in {clock(opensIn)}</p>}

        {step.at === "browsing" && gated && (
          <>
            <button className="primary" onClick={join} disabled={busy}>
              Join the line
            </button>
            <p className="muted">
              {opensIn > 0
                ? "You can line up now. Nobody is let in until it opens."
                : `${drop.admit_per_second} people are let in per second.`}
            </p>
          </>
        )}

        {step.at === "browsing" && !gated && (
          <button className="primary" onClick={take} disabled={busy || opensIn > 0}>
            Reserve one
          </button>
        )}

        {step.at === "waiting" && (
          <>
            <p className="big">
              You are number <strong>{step.position}</strong> in line
            </p>
            <p className="muted">
              {opensIn > 0
                ? "The line starts moving when the drop opens."
                : `About ${clock(Math.ceil(step.position / (drop.admit_per_second ?? 1)))} to go. Keep this page open.`}
            </p>
          </>
        )}

        {step.at === "admitted" && (
          <>
            <p className="big">It is your turn</p>
            <button className="primary" onClick={take} disabled={busy}>
              Reserve one
            </button>
            {step.until && (
              <p className="muted">Your turn lasts {clock(secondsUntil(step.until, now))} more.</p>
            )}
          </>
        )}

        {step.at === "holding" && (
          <>
            <p className="big">One is being held for you</p>
            <button className="primary" onClick={() => pay(step.purchase)} disabled={busy}>
              Pay {money(drop.price_cents)}
            </button>
            <p className="muted">
              Held for {clock(holdLeft ?? 0)}. After that it goes back on sale.
            </p>
          </>
        )}

        {step.at === "paying" && <p className="big">Taking payment…</p>}

        {step.at === "paid" && <p className="notice good">Paid. It is yours.</p>}

        {step.at === "payment_failed" && (
          <p className="notice bad">
            The payment did not go through, so your unit went back on sale. You were not charged.
          </p>
        )}

        {step.at === "sold_out" && (
          <>
            <p className="notice">Sold out for now. A unit comes back if someone does not pay.</p>
            <button onClick={take} disabled={busy || available === 0}>
              Try again
            </button>
          </>
        )}

        {step.at === "hold_expired" && (
          <>
            <p className="notice">Your hold ran out and the unit went back on sale.</p>
            <button onClick={() => setStep({ at: "browsing" })}>Start again</button>
          </>
        )}

        {message && <p className="notice bad">{message}</p>}
      </section>
    </article>
  );
}

function explain(reason: string): string {
  switch (reason) {
    case "already_holding":
      return "You already have one from this drop.";
    case "not_admitted":
      return "Your turn ran out. Join the line again.";
    case "not_started":
      return "This drop has not opened yet.";
    case "hold_expired":
      return "Your hold ran out before you paid.";
    default:
      return `The server said no: ${reason}.`;
  }
}
