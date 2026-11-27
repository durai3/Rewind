import { useCallback, useEffect, useRef, useState } from "react";

import { followMission } from "./api";
import type { RunEvent } from "./types";

export interface AsyncState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** Run ``load`` on mount and whenever ``deps`` change; the latest call wins. */
export function useAsync<T>(load: () => Promise<T>, deps: readonly unknown[]): AsyncState<T> {
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({
    data: null,
    error: null,
    loading: true,
  });
  const [tick, setTick] = useState(0);
  const loader = useRef(load);
  loader.current = load;
  useEffect(() => {
    let live = true;
    setState((s) => ({ ...s, loading: true, error: null }));
    loader
      .current()
      .then((data) => live && setState({ data, error: null, loading: false }))
      .catch((e: unknown) => live && setState({ data: null, error: e instanceof Error ? e.message : String(e), loading: false }));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { ...state, reload };
}

export interface MissionStream {
  events: RunEvent[];
  ended: boolean;
  endState: string | null;
  error: string | null;
}

/** All of a mission's events so far, live until the mission ends. */
export function useMissionStream(missionId: string): MissionStream {
  const [stream, setStream] = useState<MissionStream>({ events: [], ended: false, endState: null, error: null });
  useEffect(() => {
    setStream({ events: [], ended: false, endState: null, error: null });
    return followMission(missionId, {
      onEvents: (batch) => setStream((s) => ({ ...s, events: [...s.events, ...batch] })),
      onEnd: (endState, error) => setStream((s) => ({ ...s, ended: true, endState, error: s.error ?? error })),
      onError: (error) => setStream((s) => ({ ...s, error })),
    });
  }, [missionId]);
  return stream;
}

/** 0 -> 1 over ``durationMs`` each time ``key`` changes (for one-shot SVG animations). */
export function useProgress(key: string | number | null, durationMs: number): number {
  const [t, setT] = useState(1);
  useEffect(() => {
    if (key == null) return;
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setT(1);
      return;
    }
    let frame = 0;
    const start = performance.now();
    const step = (now: number) => {
      const p = Math.min(1, (now - start) / durationMs);
      setT(p);
      if (p < 1) frame = requestAnimationFrame(step);
    };
    setT(0);
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [key, durationMs]);
  return t;
}
