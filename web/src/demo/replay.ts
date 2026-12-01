// A sale on the server is recorded as a list of events: [ms since start, kind, ...].
// This file turns that list into what the page needs at any moment t: which
// buyer holds which unit, who has paid, how many requests were in flight. The
// page can then draw the sale live, or replay it at any speed.

export type DemoEvent = [number, string, ...(number | string | null)[]];

export type Rule = { id: string; name: string; ok: boolean; detail: string };

export type Summary = {
  sold: number;
  oversold: number;
  told_sold_out: number;
  reserve_seconds: number;
  requests_per_second: number;
  p50_ms: number | null;
  p99_ms: number | null;
  peak_in_flight: number;
  checkout_requests: number;
  orders: number;
  second_clicks_absorbed: number;
  paid: number;
  failed: number;
  payment_errors: number;
  money_taken_then_error: number;
  repeat_charges_absorbed: number;
  worker_stopped: boolean;
  charges: number;
  double_charges: number;
  rules_passed: number;
  total_seconds: number;
};

export type Run = {
  id: string;
  strategy: string;
  waiting_room: boolean;
  payment_failures: boolean;
  worker_crash: boolean;
  units: number;
  buyers: number;
  at_a_time: number;
  admit_per_second: number | null;
  workers: number;
  status: "running" | "done" | "error";
  phase: string;
  started_at: string;
  summary: Summary | null;
  rules: Rule[] | null;
  error: string | null;
};

export type Buyer = {
  number: number;
  admitted?: number;
  held?: number;
  slot?: number;
  soldOut?: number;
  order?: number;
  secondClick?: number;
  errors: { t: number; moneyTaken: boolean }[];
  charged?: number;
  repeats: number[];
  stopped?: number;
  paid?: number;
  failed?: number;
};

type Point = { t: number; a: number; b: number };

export class Replay {
  buyers = new Map<number, Buyer>();
  /** Buyer numbers in the order they got a unit. Slot k is the k-th unit taken. */
  slots: number[] = [];
  times: Record<string, number[]> = {};
  gauges: Point[] = [];
  workers: Point[] = [];
  phases: { t: number; name: string }[] = [];
  opened: number | null = null;
  count = 0;
  end = 0;

  add(events: DemoEvent[]): void {
    for (const event of events) this.apply(event);
  }

  private buyer(number: number): Buyer {
    let buyer = this.buyers.get(number);
    if (!buyer) {
      buyer = { number, errors: [], repeats: [] };
      this.buyers.set(number, buyer);
    }
    return buyer;
  }

  private apply([t, kind, a, b]: DemoEvent): void {
    this.count += 1;
    this.end = Math.max(this.end, t);
    (this.times[kind] ??= []).push(t);
    const who = typeof a === "number" ? this.buyer(a) : null;
    switch (kind) {
      case "h":
        if (who) {
          who.held = t;
          who.slot = this.slots.length;
          this.slots.push(who.number);
        }
        break;
      case "s":
        if (who) who.soldOut = t;
        break;
      case "w":
        if (who) who.admitted = t;
        break;
      case "o":
        if (who) who.order = t;
        break;
      case "d":
        if (who) who.secondClick = t;
        break;
      case "u":
      case "T":
        if (who) who.errors.push({ t, moneyTaken: kind === "T" });
        break;
      case "c":
        if (who) who.charged = t;
        break;
      case "x":
        if (who) who.repeats.push(t);
        break;
      case "k":
        if (who) who.stopped = t;
        break;
      case "p":
        if (who) who.paid = t;
        break;
      case "f":
        if (who) who.failed = t;
        break;
      case "g":
        this.gauges.push({ t, a: Number(a), b: Number(b) });
        break;
      case "W":
        this.workers.push({ t, a: Number(a), b: 0 });
        break;
      case "P":
        this.phases.push({ t, name: String(a) });
        break;
      case "O":
        this.opened = t;
        break;
    }
  }

  /** How many events of a kind happened at or before t. */
  at(kind: string, t: number): number {
    return upTo(this.times[kind] ?? [], t);
  }

  phaseAt(t: number): string {
    let name = "setup";
    for (const phase of this.phases) {
      if (phase.t > t) break;
      name = phase.name;
    }
    return name;
  }

  /** When the sale opened: the moment buyers could first try to reserve. */
  zero(): number {
    if (this.opened !== null) return this.opened;
    return this.phases.find((phase) => phase.name === "reserve")?.t ?? 0;
  }

  lastGauge(t: number): Point | null {
    return lastAtOrBefore(this.gauges, t);
  }

  workersAt(t: number): number | null {
    return lastAtOrBefore(this.workers, t)?.a ?? null;
  }
}

function upTo(sorted: number[], t: number): number {
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (sorted[mid] <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function lastAtOrBefore(points: Point[], t: number): Point | null {
  let lo = 0;
  let hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (points[mid].t <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo > 0 ? points[lo - 1] : null;
}

export type UnitLook =
  | "empty"
  | "held"
  | "ordered"
  | "paid"
  | "returned"
  | "extra-held"
  | "extra-paid";

/** What one unit slot looks like at time t, plus any short-lived highlight. */
export function unitLook(
  replay: Replay,
  slot: number,
  units: number,
  t: number,
): { look: UnitLook; buyer: Buyer | null; age: number; flash: boolean; stopped: boolean } {
  const number = replay.slots[slot];
  const buyer = number === undefined ? null : (replay.buyers.get(number) ?? null);
  if (!buyer || buyer.held === undefined || buyer.held > t) {
    return { look: "empty", buyer: null, age: 0, flash: false, stopped: false };
  }
  const extra = slot >= units;
  let look: UnitLook;
  if (buyer.failed !== undefined && buyer.failed <= t) look = "returned";
  else if (buyer.paid !== undefined && buyer.paid <= t) look = extra ? "extra-paid" : "paid";
  else if (extra) look = "extra-held";
  else if (buyer.order !== undefined && buyer.order <= t) look = "ordered";
  else look = "held";
  const flash = buyer.errors.some((error) => t >= error.t && t < error.t + 400);
  const stopped =
    buyer.stopped !== undefined &&
    buyer.stopped <= t &&
    (buyer.paid === undefined || buyer.paid > t);
  return { look, buyer, age: t - buyer.held, flash, stopped };
}

export type BuyerLook = "waiting" | "in-line" | "let-in" | "won" | "won-extra" | "sold-out";

export function buyerLook(
  replay: Replay,
  number: number,
  units: number,
  waitingRoom: boolean,
  t: number,
): BuyerLook {
  const buyer = replay.buyers.get(number);
  if (buyer?.held !== undefined && buyer.held <= t) {
    return (buyer.slot ?? 0) >= units ? "won-extra" : "won";
  }
  if (buyer?.soldOut !== undefined && buyer.soldOut <= t) return "sold-out";
  if (buyer?.admitted !== undefined && buyer.admitted <= t) return "let-in";
  if (waitingRoom && t >= (replay.phases.find((p) => p.name === "line")?.t ?? Infinity)) {
    return "in-line";
  }
  return "waiting";
}

export function seconds(ms: number): string {
  return `${(ms / 1000).toFixed(2)} s`;
}

/** The story of one buyer, in plain sentences, for the hover card. */
export function story(replay: Replay, buyer: Buyer, units: number, t: number): string[] {
  const zero = replay.zero();
  const at = (moment: number) => seconds(Math.max(0, moment - zero));
  const lines: string[] = [];
  const seen = (moment: number | undefined): moment is number =>
    moment !== undefined && moment <= t;
  if (seen(buyer.admitted)) lines.push(`Let in from the line at ${at(buyer.admitted)}`);
  if (seen(buyer.held)) {
    const slot = (buyer.slot ?? 0) + 1;
    lines.push(
      slot > units
        ? `Got unit ${slot}, which does not exist, at ${at(buyer.held)}`
        : `Reserved a unit at ${at(buyer.held)} (${ordinal(slot)} to get one)`,
    );
  }
  if (seen(buyer.soldOut)) lines.push(`Told sold out at ${at(buyer.soldOut)}`);
  if (seen(buyer.order)) {
    lines.push(
      seen(buyer.secondClick)
        ? `Clicked Pay twice; both clicks got the same order`
        : `Order created at ${at(buyer.order)}`,
    );
  }
  for (const error of buyer.errors) {
    if (!seen(error.t)) continue;
    lines.push(
      error.moneyTaken
        ? `Payment took the money but reported an error at ${at(error.t)}`
        : `Payment failed at ${at(error.t)}, nothing taken`,
    );
  }
  if (seen(buyer.stopped)) lines.push(`Worker stopped right after charging, at ${at(buyer.stopped)}`);
  for (const repeat of buyer.repeats) {
    if (seen(repeat)) lines.push(`Retry recognised as already charged at ${at(repeat)}`);
  }
  if (seen(buyer.paid)) lines.push(`Paid at ${at(buyer.paid)}`);
  if (seen(buyer.failed)) lines.push(`Payment gave up at ${at(buyer.failed)}; unit returned`);
  if (lines.length === 0) lines.push("No answer yet");
  return lines;
}

function ordinal(n: number): string {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${["th", "st", "nd", "rd"][n % 10] ?? "th"}`;
}
