// Regular hexagons in Web Mercator keep shared edges aligned on the map.
const earthRadius = 6378137;
export function hexCell(column: number, row: number): number[][] {
  const radius = 2100;
  const originX = (earthRadius * 37.6 * Math.PI) / 180;
  const originY =
    earthRadius * Math.log(Math.tan(Math.PI / 4 + (55.75 * Math.PI) / 360));
  const centerX = originX + radius * 1.5 * column;
  const centerY = originY + radius * Math.sqrt(3) * (row + column / 2);
  const ring = Array.from({ length: 6 }, (_, i) => {
    const angle = (i * Math.PI) / 3;
    const x = centerX + radius * Math.cos(angle);
    const y = centerY + radius * Math.sin(angle);
    return [
      ((x / earthRadius) * 180) / Math.PI,
      ((2 * Math.atan(Math.exp(y / earthRadius)) - Math.PI / 2) * 180) /
        Math.PI,
    ];
  });
  return [...ring, [...ring[0]]];
}
