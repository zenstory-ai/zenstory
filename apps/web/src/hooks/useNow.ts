import { useCallback, useSyncExternalStore } from "react";

interface SharedClock {
  now: number;
  timerId: number | null;
  listeners: Set<() => void>;
}

const clocks = new Map<number, SharedClock>();

function getClock(intervalMs: number): SharedClock {
  let clock = clocks.get(intervalMs);
  if (!clock) {
    clock = {
      now: Date.now(),
      timerId: null,
      listeners: new Set(),
    };
    clocks.set(intervalMs, clock);
  }
  return clock;
}

function subscribeClock(intervalMs: number, listener: () => void): () => void {
  const clock = getClock(intervalMs);
  if (clock.listeners.size === 0) {
    const current = Date.now();
    if (current - clock.now >= intervalMs) {
      clock.now = current;
    }
    clock.timerId = window.setInterval(() => {
      clock.now = Date.now();
      for (const notify of clock.listeners) {
        notify();
      }
    }, intervalMs);
  }
  clock.listeners.add(listener);

  return () => {
    clock.listeners.delete(listener);
    if (clock.listeners.size === 0) {
      if (clock.timerId !== null) {
        window.clearInterval(clock.timerId);
        clock.timerId = null;
      }
      clocks.delete(intervalMs);
    }
  };
}

function getClockSnapshot(intervalMs: number): number {
  return getClock(intervalMs).now;
}

const getServerNow = () => Date.now();

/**
 * Current time that advances every `intervalMs`, so labels such as
 * 「12 秒前」 or 「3 分钟前」 keep moving while the page stays open instead
 * of freezing at the value computed on the last unrelated re-render.
 *
 * Shares a single `setInterval` timer across all mounted consumers using the
 * same `intervalMs` bucket via `useSyncExternalStore`.
 */
export function useNow(intervalMs: number): number {
  const subscribe = useCallback(
    (onStoreChange: () => void) => subscribeClock(intervalMs, onStoreChange),
    [intervalMs],
  );
  const getSnapshot = useCallback(
    () => getClockSnapshot(intervalMs),
    [intervalMs],
  );
  return useSyncExternalStore(subscribe, getSnapshot, getServerNow);
}
