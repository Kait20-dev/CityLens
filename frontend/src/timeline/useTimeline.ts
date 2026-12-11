import { useEffect, useMemo, useRef, useState } from "react";
import type { Sector } from "../dashboard/model";
import { mode } from "../dashboard/api";
import { loadTimeline } from "./source";
import { DEFAULT_STEP_MINUTES, type TimelineData, type TimelineFrame } from "./model";

import { interpolateFrame } from "./interpolation";
import { forecastFrames } from "./forecast";

const FRAME_MS = 1000;

export interface TimelineState {
  data: TimelineData | null;
  observedCount: number;
  date: string;
  nowMs: number | null;
  clockStatus: string;
  syncClock: () => void;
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
  enabled, nowMs, clockStatus, syncClock,
}: {
  date: string;
  sectors: Sector[];
  cameraIds: string[];
  enabled: boolean;
  nowMs: number | null; clockStatus: string; syncClock: () => void;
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
  const timeBucket = nowMs === null ? null : Math.floor(nowMs / (stepMinutes * 60000));
  const networkTime = useRef(nowMs); networkTime.current = nowMs;

  useEffect(() => {
    const key = [date, stepMinutes, revision, sectorKey, cameraKey, timeBucket].join("#");
    if (!enabled || !date || networkTime.current === null || loadedKey.current === key) return;
    const controller = new AbortController();
    setLoading(true);
    setData(null);
    setError(null);
    loadTimeline(
      { date, stepMinutes, ...inputs.current, nowMs: networkTime.current },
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
  }, [date, stepMinutes, revision, sectorKey, cameraKey, enabled, timeBucket]);

  // A new day or step means new frames: go back to the live view.
  useEffect(() => {
    setIndex(null);
    setPlaying(false);
  }, [date, stepMinutes]);

  useEffect(() => { if (!enabled) setPlaying(false); }, [enabled]);
  const viewData = useMemo(() => data && networkTime.current !== null ? { ...data, frames: [...data.frames,...forecastFrames(data.frames,date,stepMinutes,networkTime.current)] } : data, [data,date,stepMinutes,timeBucket]);
  const count = viewData?.frames.length ?? 0;
  useEffect(() => {
    if (!playing || !count) return;
    const timer = setInterval(() => {
      setIndex((current) => {
        const next = current === null ? 0 : Math.floor(current) + 1;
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
  const selectedFrame = useMemo(() => safeIndex === null ? null : interpolateFrame(viewData!.frames,safeIndex),[safeIndex,viewData]);
  return {
    data: viewData, observedCount: data?.frames.length ?? 0, date, nowMs, clockStatus, syncClock,
    loading,
    error,
    stepMinutes,
    setStepMinutes,
    index: safeIndex,
    frame: selectedFrame,
    select: (value) => {
      setPlaying(false);
      setIndex(value);
    },
    playing,
    togglePlay: () => {
      if (!count) return;
      // Replaying from the end (or from live) starts at the first frame.
      if (!playing && (safeIndex === null || safeIndex === count - 1)) setIndex(0);
      else if (!playing && safeIndex !== null) setIndex(Math.floor(safeIndex));
      setPlaying(!playing);
    },
    speed,
    setSpeed,
    reload: () => setRevision((value) => value + 1),
  };
}
