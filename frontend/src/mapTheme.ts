import type { StyleSpecification } from "maplibre-gl";
function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object")
    return Object.fromEntries(
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, item]) => [key, canonical(item)]),
    );
  return value;
}
function equal(a: unknown, b: unknown) {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}
// Application sources (sectors) and layers must survive a palette change.
export function canPatchStyle(
  current: StyleSpecification,
  target: StyleSpecification,
) {
  if (
    !Object.entries(target.sources).every(([id, source]) =>
      equal(current.sources[id], source),
    ) ||
    current.glyphs !== target.glyphs ||
    !equal(current.sprite, target.sprite)
  )
    return false;
  return target.layers.every((layer) => {
    const before = current.layers.find((l) => l.id === layer.id);
    if (!before) return false;
    const shape = { ...layer },
      beforeShape = { ...before };
    delete shape.paint;
    delete beforeShape.paint;
    return equal(shape, beforeShape);
  });
}
export function changedPaint(
  current: StyleSpecification,
  target: StyleSpecification,
) {
  const changes: { id: string; property: string; value: unknown }[] = [];
  for (const layer of target.layers) {
    const before = current.layers.find((l) => l.id === layer.id);
    const oldPaint = (before?.paint ?? {}) as Record<string, unknown>,
      newPaint = (layer.paint ?? {}) as Record<string, unknown>;
    for (const property of new Set([
      ...Object.keys(oldPaint),
      ...Object.keys(newPaint),
    ])) {
      if (!equal(oldPaint[property], newPaint[property]))
        changes.push({
          id: layer.id,
          property,
          value: newPaint[property] ?? null,
        });
    }
  }
  return changes;
}
