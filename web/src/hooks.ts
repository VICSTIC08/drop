import { useEffect, useState } from "react";

/** The current time, refreshed a few times a second, for countdowns. */
export function useNow(everyMs = 250): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

export function secondsUntil(when: string | null | undefined, now: number): number {
  if (!when) return 0;
  return Math.max(0, Math.ceil((new Date(when).getTime() - now) / 1000));
}

export function clock(totalSeconds: number): string {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function money(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}
