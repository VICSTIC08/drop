// Everything the page knows about the backend lives in this file: the shapes of
// the answers (types) and one function per endpoint.

export type Drop = {
  id: string;
  name: string;
  total_units: number;
  strategy: string;
  hold_seconds: number;
  price_cents: number;
  available: number;
  admit_per_second: number | null;
  admit_seconds: number;
  queue_mode: "fifo" | "lottery";
  starts_at: string | null;
  created_at: string;
};

export type Stock = { available: number; total_units: number };

export type QueuePlace = {
  status: "waiting" | "admitted" | "not_in_line";
  position: number | null;
  admitted_until: string | null;
};

export type Hold = { hold_id: string; drop_id: string; user_id: string; expires_at: string };

export type Order = {
  id: string;
  hold_id: string;
  status: "pending" | "paid" | "failed";
  amount_cents: number;
};

export type NewDrop = {
  name: string;
  total_units: number;
  strategy: string;
  hold_seconds: number;
  admit_per_second?: number;
  queue_mode?: "fifo" | "lottery";
  starts_at?: string;
};

/** A refusal from the server: the HTTP status and the reason it gave. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public reason: string,
  ) {
    super(reason);
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    let reason = response.statusText;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") reason = body.detail;
    } catch {
      // The body was not JSON; keep the status text.
    }
    throw new ApiError(response.status, reason);
  }
  return (await response.json()) as T;
}

const as = (userId: string) => ({ "X-User-Id": userId });

export const listDrops = () => call<Drop[]>("/drops");

export const getDrop = (id: string) => call<Drop>(`/drops/${id}`);

export const createDrop = (drop: NewDrop, adminToken: string) =>
  call<Drop>("/drops", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(adminToken ? { "X-Admin-Token": adminToken } : {}),
    },
    body: JSON.stringify(drop),
  });

export const joinQueue = (dropId: string, userId: string) =>
  call<QueuePlace>(`/drops/${dropId}/queue`, { method: "POST", headers: as(userId) });

export const reserve = (dropId: string, userId: string) =>
  call<Hold>(`/drops/${dropId}/reservations`, { method: "POST", headers: as(userId) });

export const checkout = (holdId: string, userId: string, idempotencyKey: string) =>
  call<Order>(`/reservations/${holdId}/checkout`, {
    method: "POST",
    headers: { ...as(userId), "Idempotency-Key": idempotencyKey },
  });

export const getOrder = (id: string) => call<Order>(`/orders/${id}`);

/**
 * Open the live stock stream. The browser keeps one connection open and calls
 * `onStock` every time the server writes a new number down it. If the
 * connection drops, EventSource reconnects by itself.
 */
export function watchStock(
  dropId: string,
  onStock: (stock: Stock) => void,
  onConnection: (live: boolean) => void,
): () => void {
  const source = new EventSource(`/drops/${dropId}/events`);
  source.addEventListener("stock", (event) => {
    onStock(JSON.parse((event as MessageEvent<string>).data) as Stock);
  });
  source.onopen = () => onConnection(true);
  source.onerror = () => onConnection(false);
  return () => source.close();
}
