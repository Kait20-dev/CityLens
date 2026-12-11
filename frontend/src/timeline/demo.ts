import type { Sector } from "../dashboard/model";
import { frameWindows, type LoadValues, type TimelineData } from "./model";

// SYNTHETIC. A daily wave over the demo sectors, the same shape as demo.ts history.
// It exists only to show the timeline without a backend and is labelled as synthetic.
const MAX_SCORE = 10;
const clamp = (value: number) => Math.max(0, Math.min(MAX_SCORE, value));
const wave = (hour: number) => Math.max(0, Math.sin(((hour - 6) / 18) * Math.PI));

function load(congestion: number): LoadValues {
  const value = Number(clamp(congestion).toFixed(1));
  return { congestion: value, density: Number((value * 0.2).toFixed(2)), flow: Math.round(value * 180) };
}

export function demoTimeline(
  date: string,
  stepMinutes: number,
  sectors: Sector[],
  cameraIds: string[],
  nowMs = Date.now(),
): TimelineData {
  const frames = frameWindows(date, stepMinutes, nowMs).map((window) => {
    const middle = (Date.parse(window.start) + Date.parse(window.end)) / 2;
    const moscow = new Date(middle + 10800000);
    const hour = moscow.getUTCHours() + moscow.getUTCMinutes() / 60;
    const sectorLoads = Object.fromEntries(sectors.map((sector, i) => {
      // Small phase shifts keep neighbouring sectors from peaking in lockstep.
      const base = sector.congestion ?? 5;
      return [sector.id, load(base * (0.15 + 0.85 * wave(hour + ((i % 5) - 2) * 0.4)))];
    }));
    const cameraLoads = Object.fromEntries(cameraIds.map((id, i) =>
      [id, load(8.6 * wave(hour + ((i % 3) - 1) * 0.5) * (0.7 + 0.05 * i))]));
    return { ...window, sectors: sectorLoads, cameras: cameraLoads };
  });
  return { frames, stepMinutes, synthetic: true, source: "demo", warning: null };
}
