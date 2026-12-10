import { useEffect, useRef, useState } from "react";
import type { Sector } from "../dashboard/model";
import { mode } from "../dashboard/api";
import { loadTimeline } from "./source";
import { DEFAULT_STEP_MINUTES, type TimelineData, type TimelineFrame } from "./model";

const FRAME_MS = 1000;

export interface TimelineState {
  data: TimelineData | null;
  loading: boolean;
  error: string | null;
  stepMinutes: number;
  setStepMinutes: (value: number) => void;
  // null is the live view: the map shows the regular polled snapshot.
  index: number | null;
  frame: TimelineFrame | null;
  select: (index: number | null) => void;
  playing: boolean;
  togglePlay: () => void;
  speed: number;
  setSpeed: (value: number) => void;
  reload: () => void;
}

export function useTimeline({
  date,
  sectors,
  cameraIds,
  enabled,
}: {
  date: string;
  sectors: Sector[];
  cameraIds: string[];
  enabled: boolean;
}): TimelineState {
  const [data, setData] = useState<TimelineData | null>(null),
    [loading, setLoading] = useState(false),
    [error, setError] = useState<string | null>(null),
    [stepMinutes, setStepMinutes] = useState(DEFAULT_STEP_MINUTES),
    [index, setIndex] = useState<number | null>(null),
    [playing, setPlaying] = useState(false),
    [speed, setSpeed] = useState(1),
    [revision, setRevision] = useState(0);
  // The dashboard polls every 15 s with new array identities; reload only when ids change.
  const sectorKey = sectors.map((s) => s.id).join("|"),
    cameraKey = cameraIds.join("|");
  const inputs = useRef({ sectors, cameraIds });
  inputs.current = { sectors, cameraIds };
  const loadedKey = useRef("");

  useEffect(() => {
    const key = [date, stepMinutes, revision, sectorKey, cameraKey].join("#");
    if (!enabled || loadedKey.current === key) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    loadTimeline(
      { date, stepMinutes, ...inputs.current },
      controller.signal,
      mode,
      import.meta.env.VITE_DASHBOARD_URL,
    )
      .then((result) => {
        if (controller.signal.aborted) return;
        loadedKey.current = key;
        setData(result);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setData(null);
        setError(reason instanceof Error ? reason.message : "Не удалось загрузить таймлайн");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [date, stepMinutes, revision, sectorKey, cameraKey, enabled]);

  // A new day or step means new frames: go back to the live view.
  useEffect(() => {
    setIndex(null);
    setPlaying(false);
  }, [date, stepMinutes]);

  const count = data?.frames.length ?? 0;
  useEffect(() => {
    if (!playing || !count) return;
    const timer = setInterval(() => {
      setIndex((current) => {
        const next = current === null ? 0 : current + 1;
        if (next >= count) {
          setPlaying(false);
          return count - 1;
        }
        return next;
      });
    }, FRAME_MS / speed);
    return () => clearInterval(timer);
  }, [playing, speed, count]);

  const safeIndex = index !== null && index < count ? index : null;
  return {
    data,
    loading,
    error,
    stepMinutes,
    setStepMinutes,
    index: safeIndex,
    frame: safeIndex === null ? null : data!.frames[safeIndex],
    select: (value) => {
      setPlaying(false);
      setIndex(value);
    },
    playing,
    togglePlay: () => {
      if (!count) return;
      // Replaying from the end (or from live) starts at the first frame.
      if (!playing && (safeIndex === null || safeIndex === count - 1)) setIndex(0);
      setPlaying(!playing);
    },
    speed,
    setSpeed,
    reload: () => setRevision((value) => value + 1),
  };
}
