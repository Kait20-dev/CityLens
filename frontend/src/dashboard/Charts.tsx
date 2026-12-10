import { useId, useState } from "react";
import type { Sample } from "./model";
import { display } from "./model";
export function LineChart({
  samples,
  field,
}: {
  samples: Sample[];
  field: "people" | "flow" | "density" | "congestion";
}) {
  const id = useId().replace(/:/g, ""),
    [selected, setSelected] = useState<number | null>(null);
  const valid = samples
    .map((s, i) => ({ s, i, v: s[field] }))
    .filter((p) => p.v !== null);
  if (!valid.length)
    return <div className="no-data">Нет данных за выбранный период</div>;
  const max = Math.max(1, ...valid.map((p) => p.v!)) * 1.15;
  const x = (i: number) => 45 + (i / Math.max(1, samples.length - 1)) * 695,
    y = (v: number) => 185 - (v / max) * 160;
  let path = "",
    previous = -2;
  for (const p of valid) {
    path += (p.i === previous + 1 ? "L" : "M") + `${x(p.i)},${y(p.v!)} `;
    previous = p.i;
  }
  const point =
    selected === null
      ? valid.at(-1)!
      : (valid.find((p) => p.i === selected) ?? valid.at(-1)!);
  return (
    <div className="chart">
      <svg
        viewBox="0 0 760 220"
        role="group"
        tabIndex={0}
        aria-label="График. Стрелки влево и вправо выбирают измерение. Home и End выбирают первое и последнее."
        aria-describedby={id + "-value"}
        onKeyDown={(event) => {
          const current = valid.findIndex((p) => p.i === point.i);
          const next =
            event.key === "ArrowLeft"
              ? Math.max(0, current - 1)
              : event.key === "ArrowRight"
                ? Math.min(valid.length - 1, current + 1)
                : event.key === "Home"
                  ? 0
                  : event.key === "End"
                    ? valid.length - 1
                    : null;
          if (next !== null) {
            event.preventDefault();
            setSelected(valid[next].i);
          }
        }}
      >
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#168eff" stopOpacity=".6" />
            <stop offset="1" stopColor="#168eff" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0, 1, 2, 3, 4].map((i) => (
          <g key={i}>
            <line
              x1="45"
              x2="740"
              y1={25 + i * 40}
              y2={25 + i * 40}
              stroke="#28364b"
            />
            <text x="3" y={29 + i * 40}>
              {display((max * (4 - i)) / 4, field === "density" ? 2 : 0)}
            </text>
          </g>
        ))}
        {samples
          .filter(
            (_, i) => i % Math.max(1, Math.floor(samples.length / 10)) === 0,
          )
          .map((s) => (
            <text
              key={s.timestamp}
              x={x(samples.indexOf(s))}
              y="209"
              textAnchor="middle"
            >
              {new Date(s.timestamp).toLocaleTimeString("ru-RU", {
                hour: "2-digit",
                minute: "2-digit",
              })}
            </text>
          ))}
        {!samples.some((s) => s[field] === null) && (
          <path d={path + `L740,185 L45,185 Z`} fill={"url(#" + id + ")"} />
        )}
        <path d={path} fill="none" stroke="#21b5ff" strokeWidth="2.5" />
        <line
          x1={x(point.i)}
          x2={x(point.i)}
          y1="20"
          y2="185"
          stroke="#8394b1"
          strokeDasharray="4 4"
        />
        <circle
          cx={x(point.i)}
          cy={y(point.v!)}
          r="5"
          fill="#168cff"
          stroke="#a9e3ff"
          strokeWidth="2"
        />
        {valid.map((p) => (
          <circle
            key={p.i}
            cx={x(p.i)}
            cy={y(p.v!)}
            r="9"
            fill="transparent"
            onMouseEnter={() => setSelected(p.i)}
            onClick={() => setSelected(p.i)}
          />
        ))}
      </svg>
      <output id={id + "-value"} className="chart-tooltip" aria-live="polite">
        {new Date(point.s.timestamp).toLocaleTimeString("ru-RU", {
          hour: "2-digit",
          minute: "2-digit",
        })}
        <strong>
          {display(point.v, field === "density" ? 2 : 0)}{" "}
          {field === "flow"
            ? "чел./мин"
            : field === "density"
              ? "чел./м²"
              : field === "people"
                ? "чел."
                : "/ 10"}
        </strong>
      </output>
    </div>
  );
}
export function FlowDonut({
  entries,
  exits,
}: {
  entries: number | null;
  exits: number | null;
}) {
  if (entries === null || exits === null)
    return <div className="no-data">Нет данных о пересечениях</div>;
  const total = entries + exits,
    p = total ? entries / total : 0;
  return (
    <div className="donut-row">
      <div
        className="donut"
        style={{
          background: `conic-gradient(#159eff 0 ${p * 100}%, #8d43e6 ${p * 100}% 100%)`,
        }}
      >
        <div>
          <strong>{total}</strong>
          <small>пересечений</small>
        </div>
      </div>
      <div className="donut-legend">
        <p>
          <i />
          Вход в зону{" "}
          <b>
            {entries} ({display(p * 100)}%)
          </b>
        </p>
        <p>
          <i />
          Выход из зоны{" "}
          <b>
            {exits} ({display((1 - p) * 100)}%)
          </b>
        </p>
      </div>
    </div>
  );
}
