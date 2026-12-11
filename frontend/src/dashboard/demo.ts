import { moscowDayStart } from "../moscowTime";
import { hexCell } from "./hexGrid";
import type { Dashboard, Sample, Query } from "./model";
function history(date: string, minutes: number, seed: number): Sample[] {
  return Array.from({ length: 49 }, (_, i) => {
    const hour = i / 2;
    const wave = Math.max(0, Math.sin(((hour - 6) / 18) * Math.PI));
    return {
      timestamp: new Date(
        moscowDayStart(date) + i * 1800000,
      ).toISOString(),
      people: Math.round(7 + 3 * Math.sin(i * 1.6 + seed) + wave * 2),
      flow: Math.round(
        (180 + wave * 1450 + Math.sin(i * 1.4 + seed) * 100) *
          Math.min(minutes / 15, 1),
      ),
      density: Number((0.08 + wave * 1.25).toFixed(2)),
      congestion: Number((wave * 8.6).toFixed(1)),
    };
  });
}
export function demoDashboard(q: Query): Dashboard {
  const timestamp = q.date + "T18:15:00Z";
  const cameras = Array.from({ length: 8 }, (_, i) => ({
    id: "K-" + String(i + 1).padStart(2, "0"),
    name: "Камера К-" + String(i + 1).padStart(2, "0"),
    address:
      i === 0 ? "Тверская ул., д. 10" : "Демонстрационная точка " + (i + 1),
    location: {
      latitude: 55.68 + (i % 4) * 0.065,
      longitude: 37.48 + Math.floor(i / 4) * 0.2,
    },
    status: "online" as const,
    previewUrl: i === 0 ? "/assets/camera-preview.png" : null,
    streamUrl: null,
    fps: 10,
    people: 8 + i,
    density: Number((0.1 + i * 0.18).toFixed(2)),
    flow: 172 + i * 11,
    entries: 24 + i,
    exits: 17 + i,
    quality: 0.94,
    zone: {
      id: "zone-" + i,
      name: "Пешеходная зона",
      points: [
        { x: 0.26, y: 0.32 },
        { x: 0.62, y: 0.24 },
        { x: 0.94, y: 0.9 },
        { x: 0.12, y: 0.95 },
      ],
      length: 20,
      width: 3,
      area: 60,
      confidence: 0.88,
    },
    history: history(q.date, q.minutes, i),
  }));
  return {
    timestamp, cameras, sectors: demoSectors(timestamp), history: history(q.date, q.minutes, 1),
    summary: { peopleToday: 23517, averageDensity: 0.84 },
    services: ["Backend", "Geometry", "Vision Engine", "База данных"].map(
      (name) => ({ name, status: "online" })),
    events: [
      ["Рост плотности", "warning", "1,82 чел./м² (+0,47)"],
      ["Высокая загруженность", "critical", "Уровень: 9 / 10"],
      ["Аномальный поток", "warning", "172 чел. / 15 мин"],
      ["Пик потока", "info", "1 628 чел./мин"],
      ["Камера онлайн", "info", "Восстановлена связь"],
    ].map(([type, severity, message], i) => ({
      id: "demo-event-" + i, cameraId: cameras[i].id,
      timestamp: new Date(Date.parse(timestamp) - i * 420000).toISOString(),
      type, severity: severity as "info" | "warning" | "critical", message,
    })),
  };
}

export function demoSectors(timestamp: string): Dashboard["sectors"] {
  const sectors = [];
  for (let x = -6; x <= 6; x++)
    for (let y = -12; y <= 12; y++) {
      const dx = x / 6,
        dy = (y + x / 2) / 9;
      if (dx * dx + dy * dy > 1) continue;
      const congestion = Math.max(
        0,
        Math.min(
          10,
          9.7 - 6 * (dx * dx + dy * dy) + Math.sin(x * 2 + y * 3) * 2,
        ),
      );
      sectors.push({
        id: `demo-${x}-${y}`,
        name: `Сектор ${x + 7}·${y + 13}`,
        coordinates: [hexCell(x, y)],
        congestion,
        density: congestion * 0.2,
        flow: Math.round(congestion * 180),
        timestamp,
      });
    }
  return sectors;
}
