import { Pause, Play, RefreshCw, Radio, SkipBack, SkipForward } from "lucide-react";
import type { Metric } from "../dashboard/model";
import { display } from "../dashboard/model";
import type { TimelineState } from "./useTimeline";
import { cityScore, loadLevel, SPEED_OPTIONS, STEP_OPTIONS, timeLabel } from "./model";
import "./timeline.css";

const metricName: Record<Metric, string> = {
  density: "плотность",
  flow: "поток",
  congestion: "загруженность",
};
const SOURCE_NAME = {
  demo: "Демо",
  timeline: "Timeline API",
  batch: "Dashboard API",
  zones: "Аналитика зон",
} as const;

export function TimelineBar({ timeline, metric }: { timeline: TimelineState; metric: Metric }) {
  const { data, frame, index, loading, error } = timeline;
  const frames = data?.frames ?? [];
  const last = frames.length - 1;
  const scores = frames.map((f) => (f.failed ? null : cityScore(f, metric)));
  const current = frame ? timeLabel(frame.start) + "–" + timeLabel(frame.end) : "Сейчас";
  const step = (delta: number) => {
    if (!frames.length) return;
    const from = index ?? (delta > 0 ? -1 : frames.length);
    timeline.select(Math.max(0, Math.min(last, from + delta)));
  };
  return (
    <section className="timeline-bar" aria-label="Таймлайн загрузки камер">
      <div className="timeline-head">
        <h2>Таймлайн загрузки</h2>
        <strong aria-live="polite">{current}</strong>
        {frame && index !== null && (
          <span className="timeline-score">
            {metricName[metric]} города: {display(scores[index], 1)}
            {scores[index] !== null && " / 10"}
          </span>
        )}
        {data && <span className="timeline-source">{SOURCE_NAME[data.source]}</span>}
        {data?.synthetic && <span className="timeline-synthetic">Синтетические данные</span>}
      </div>
      <div className="timeline-controls">
        <button type="button" onClick={() => step(-1)} disabled={!frames.length || index === 0} aria-label="Предыдущий интервал">
          <SkipBack size={14} />
        </button>
        <button type="button" onClick={timeline.togglePlay} disabled={!frames.length} aria-label={timeline.playing ? "Пауза" : "Воспроизвести"}>
          {timeline.playing ? <Pause size={14} /> : <Play size={14} />}
        </button>
        <button type="button" onClick={() => step(1)} disabled={!frames.length || index === last} aria-label="Следующий интервал">
          <SkipForward size={14} />
        </button>
        <button type="button" className="timeline-live" aria-pressed={index === null} onClick={() => timeline.select(null)}>
          <Radio size={14} /> Сейчас
        </button>
        <select aria-label="Скорость воспроизведения" value={timeline.speed} onChange={(e) => timeline.setSpeed(Number(e.target.value))}>
          {SPEED_OPTIONS.map((value) => (
            <option key={value} value={value}>{value}×</option>
          ))}
        </select>
        <select aria-label="Шаг таймлайна" value={timeline.stepMinutes} onChange={(e) => timeline.setStepMinutes(Number(e.target.value))}>
          {STEP_OPTIONS.map((value) => (
            <option key={value} value={value}>{value === 60 ? "1 час" : value + " мин"}</option>
          ))}
        </select>
        <button type="button" onClick={timeline.reload} disabled={loading} aria-label="Обновить таймлайн">
          <RefreshCw size={14} />
        </button>
      </div>
      {frames.length > 0 && (
        <>
          <div className="timeline-bars" aria-hidden="true">
            {frames.map((f, i) => {
              const level = loadLevel(scores[i]);
              return (
                <button
                  type="button"
                  tabIndex={-1}
                  key={f.start}
                  className={"timeline-tick" + (i === index ? " selected" : "") + (f.failed ? " failed" : "")}
                  data-level={level ?? "none"}
                  style={{ height: scores[i] === null ? "100%" : Math.max(8, scores[i]! * 10) + "%" }}
                  title={timeLabel(f.start) + " · " + (f.failed ? "ошибка загрузки" : scores[i] === null ? "нет измерения" : display(scores[i], 1) + " / 10")}
                  onClick={() => timeline.select(i)}
                />
              );
            })}
          </div>
          <input
            type="range"
            className="timeline-range"
            min={0}
            max={last}
            value={index ?? last}
            aria-label="Время кадра"
            aria-valuetext={frame ? current : "Сейчас, последние данные"}
            onChange={(e) => timeline.select(Number(e.target.value))}
          />
          <div className="timeline-axis" aria-hidden="true">
            <span>{timeLabel(frames[0].start)}</span>
            <span>{timeLabel(frames[last].end)}</span>
          </div>
        </>
      )}
      {loading && <p className="timeline-note" role="status">Загрузка интервалов…</p>}
      {!loading && error && (
        <p className="timeline-note timeline-error" role="alert">
          {error} <button type="button" onClick={timeline.reload}>Повторить</button>
        </p>
      )}
      {!loading && !error && data && !frames.length && (
        <p className="timeline-note">Нет завершённых интервалов за выбранную дату.</p>
      )}
      {data?.warning && <p className="timeline-note">{data.warning}</p>}
      {frame && (
        <p className="timeline-note">
          Карта показывает измерения за интервал. Камеры без зон и точки ЦОДД остаются без оценки загрузки.
        </p>
      )}
    </section>
  );
}
