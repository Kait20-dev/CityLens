import type { Sector } from './model';

type Point = [number, number];
const radius = 6378137;
const project = ([lng, lat]: number[]): Point => [radius * lng * Math.PI / 180, radius * Math.log(Math.tan(Math.PI / 4 + lat * Math.PI / 360))];
const unproject = ([x, y]: Point): number[] => [x / radius * 180 / Math.PI, (2 * Math.atan(Math.exp(y / radius)) - Math.PI / 2) * 180 / Math.PI];
const cross = (a: Point, b: Point, p: Point) => (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);

// Each parent owns a central hexagon and six neighbours, all fully inside it.
// This leaves corner gaps rather than fabricating clipped edge cells.
function children(polygon: Point[]): Point[][] {
  const center: Point = [polygon.reduce((sum, p) => sum + p[0], 0) / 6, polygon.reduce((sum, p) => sum + p[1], 0) / 6];
  const centers: Point[] = [center, ...polygon.map((p, i): Point => [
    center[0] + (p[0] + polygon[(i + 1) % 6][0] - 2 * center[0]) / 3,
    center[1] + (p[1] + polygon[(i + 1) % 6][1] - 2 * center[1]) / 3,
  ])];
  return centers.map(origin => polygon.map((p): Point => [origin[0] + (p[0] - center[0]) / 3, origin[1] + (p[1] - center[1]) / 3]));
}

export const detailLevel = (zoom: number) => zoom >= 13 ? 2 : zoom >= 11 ? 1 : 0;

export function detailSectors(sectors: Sector[], level: number): Sector[] {
  if (!level) return sectors;
  const depth = Math.min(2, Math.max(0, Math.floor(level)));
  return sectors.flatMap((sector) => {
    // Arbitrary backend polygons, holes and non-hexagonal regions stay intact.
    if (sector.coordinates.length !== 1 || sector.coordinates[0].length !== 7) return [sector];
    const polygon = sector.coordinates[0].slice(0, -1).map(project);
    const turns = polygon.map((p, i) => cross(p, polygon[(i + 1) % 6], polygon[(i + 2) % 6]));
    const sign = Math.sign(turns[0]);
    if (!sign || turns.some(turn => turn * sign <= 0)) return [sector];
    let cells = [polygon];
    for (let step = 0; step < depth; step++) {
      const next: Point[][] = [];
      for (const parent of cells) {
        const group = children(parent);
        // Every generation must stay inside its own immediate parent.
        if (group.some(cell => cell.some(p => parent.some((a, i) => cross(a, parent[(i + 1) % 6], p) * sign < -0.01)))) return [sector];
        next.push(...group);
      }
      cells = next;
    }
    return cells.map(cell => {
      const ring = cell.map(unproject);
      ring.push([...ring[0]]);
      // Source IDs and readings are preserved: subdivision is only visual.
      return {...sector, coordinates: [ring]};
    });
  });
}
