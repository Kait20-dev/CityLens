import { Clock3, Pause, Play, RefreshCw, Radio, SkipBack, SkipForward } from "lucide-react";
import type { Metric } from "../dashboard/model";
import { display } from "../dashboard/model";
import type { TimelineState } from "./useTimeline";
import { cityScore, dayWindows, loadLevel, SPEED_OPTIONS, STEP_OPTIONS, timeLabel } from "./model";
import "./timeline.css";

const metricName: Record<Metric, string> = {
  density: "Плотность",
  flow: "Поток",
  congestion: "Загруженность",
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
  const slots = dayWindows(timeline.date, timeline.stepMinutes);
  const scores = frames.map((f) => (f.failed ? null : cityScore(f, metric)));
  const current = frame ? timeLabel(frame.start) + "–" + timeLabel(frame.end) : "Сейчас";
  const shownScore = frame === null ? null : cityScore(frame,metric);
  const step = (delta: number) => {
    if (!frames.length) return;
    const from = index === null ? (delta > 0 ? Math.max(-1,timeline.observedCount-1) : timeline.observedCount) : Math.round(index);
    timeline.select(Math.max(0, Math.min(last, from + delta)));
  };
  return (
    <section className="timeline-bar" aria-label="Таймлайн загрузки камер">
      <div className="timeline-top">
        <div className="timeline-title">
          <h2><Clock3 size={15} /> Таймлайн загрузки</h2>
          <p>{metricName[metric]} · МСК · 00:00–00:00 следующего дня</p>
        </div>
        <div className="timeline-now" aria-live="polite">
          <strong>{frame?.forecast && <span className="forecast-badge">Прогноз</span>}{frame?.interpolated && <span className="forecast-badge">Переход</span>}{current}</strong>
          <span>
            {frame
              ? shownScore === null ? "Нет данных для оценки" : display(shownScore, 1) + " / 10"
              : "Живой срез на карте"}
          </span>
        </div>
        <div className="timeline-controls">
          <button type="button" onClick={() => step(-1)} disabled={!frames.length || index === 0} aria-label="Предыдущий интервал">
            <SkipBack size={14} />
          </button>
          <button type="button" className="timeline-play" onClick={timeline.togglePlay} disabled={!frames.length} aria-label={timeline.playing ? "Пауза" : "Воспроизвести"}>
            {timeline.playing ? <Pause size={15} /> : <Play size={15} />}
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
      </div>
      {slots.length > 0 && (
        <div className="timeline-track">
          <div className="timeline-bars" aria-hidden="true">
            {slots.map((window, i) => {
              const f = frames[i];
              const future = !f;
              const predicted = f?.forecast === true;
              const level = future ? null : loadLevel(scores[i]);
              return (
                <button
                  type="button"
                  tabIndex={-1}
                  key={window.start}
                  disabled={future}
                  className={"timeline-tick" + (index !== null && i === Math.round(index) ? " selected" : "") + (f?.failed ? " failed" : "") + (future ? " future" : "") + (predicted ? " forecast" : "")}
                  data-level={level ?? "none"}
                  style={{ height: future || scores[i] === null ? "100%" : Math.max(6, scores[i]! * 10) + "%" }}
                  title={timeLabel(window.start) + "–" + timeLabel(window.end) + " МСК · " + (future ? "нет прогноза: недостаточно данных" : predicted ? "Прогноз · " + (scores[i] === null ? "нет оценки" : display(scores[i],1) + " / 10") : f.failed ? "ошибка загрузки" : scores[i] === null ? "нет измерения" : display(scores[i], 1) + " / 10")}
                  onClick={() => timeline.select(i)}
                />
              );
            })}
          </div>
          <input
            type="range"
            className="timeline-range"
            step={0.01}
            min={0}
            max={slots.length - 1}
            disabled={!frames.length}
            value={index ?? Math.max(0,timeline.observedCount-1)}
            aria-label="Время кадра"
            aria-valuetext={frame ? (frame.forecast ? "Прогноз, " : "") + current : "Сейчас, последние данные"}
            onChange={(e) => timeline.select(Math.min(last,Number(e.target.value)))}
          />
          <div className="timeline-axis" aria-hidden="true">
            {[0,4,8,12,16,20,24].map(hour => (
              <span key={hour} style={{left:(hour/24*100)+"%"}} title={hour===24?"00:00 следующего дня, МСК":undefined}>{String(hour%24).padStart(2,"0")}:00</span>
            ))}
          </div>
        </div>
      )}
      <p className="timeline-clock" role="status">{timeline.clockStatus}{timeline.nowMs !== null && " · " + new Date(timeline.nowMs).toLocaleTimeString("ru-RU",{timeZone:"Europe/Moscow"})} <button type="button" onClick={timeline.syncClock}>Синхронизировать время</button></p>
      <div className="timeline-footer">
        <div className="timeline-legend" aria-hidden="true">
          <span>Низкая</span>
          {[0, 1, 2, 3, 4].map((level) => <i key={level} data-level={level} />)}
          <span>Высокая</span>
          <i data-level="none" /> <span>Нет данных</span>
          <i className="forecast-key" /> <span>Прогноз · штриховка</span>
        </div>
        {data && <span className="timeline-source">Источник: {SOURCE_NAME[data.source]}</span>}
        {data?.synthetic && <span className="timeline-synthetic">Синтетические данные</span>}
      </div>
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
      {frames.some(item=>item.forecast) && <p className="timeline-note forecast-note">Прогноз — оценка Frontend по тренду последних 6 интервалов, не измерения Backend. Точность не оценивалась; дальний прогноз ориентировочный.</p>}
      {data && !frames.some(item=>item.forecast) && slots.length>timeline.observedCount && <p className="timeline-note">Прогноз недоступен: нужны минимум 3 завершённых интервала и актуальное последнее измерение.</p>}
      {frame?.interpolated && <p className="timeline-note">Промежуточный цвет — визуальная интерполяция между соседними кадрами, не отдельное измерение.</p>}
      {frame && (
        <p className="timeline-note">
          {frame.forecast ? "Карта выше показывает прогноз, а не измерения." : "Карта выше показывает выбранный интервал."} Точки ЦОДД остаются без оценки загрузки: историческая телеметрия не подключена.
        </p>
      )}
    </section>
  );
}
