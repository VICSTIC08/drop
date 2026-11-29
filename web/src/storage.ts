// Small things remembered in this browser only: who you are (a random id, there
// are no accounts) and what you were in the middle of buying. Browser storage
// can be switched off or full, so every read and write is allowed to fail.

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Not remembered; the page still works until it is reloaded.
  }
}

let fallbackUserId: string | null = null;

export function userId(): string {
  const saved = read("drop.user");
  if (saved) return saved;
  fallbackUserId ??= crypto.randomUUID();
  write("drop.user", fallbackUserId);
  return fallbackUserId;
}

export type Purchase = {
  holdId: string;
  expiresAt: string;
  idempotencyKey: string;
  orderId?: string;
};

export function loadPurchase(dropId: string): Purchase | null {
  const saved = read(`drop.purchase.${dropId}`);
  if (!saved) return null;
  try {
    return JSON.parse(saved) as Purchase;
  } catch {
    return null;
  }
}

export function savePurchase(dropId: string, purchase: Purchase | null): void {
  write(`drop.purchase.${dropId}`, purchase ? JSON.stringify(purchase) : null);
}
