import { ProcessedVideo } from "./ProcessedVideo";
import { ReportsPanel } from "./ReportsPanel";
import { useTheme } from "./theme";
import {
  Sun,
  Moon,
  House,
  Video,
  Layers,
  ChartNoAxesCombined,
  FileText,
  MapPin,
  Bell,
  Settings,
  Users,
  ShieldCheck,
  Scan,
  MapPinned,
} from "lucide-react";
import { useEffect, useState } from "react";
import CoveragePage from "../coverage/CoveragePage";
import type { ReactNode } from "react";
import { loadDashboard, mode } from "./api";
import {
  emptyDashboard,
  display,
  type DashboardCamera,
  type Metric,
} from "./model";
import { CityMap } from "./CityMap";
import { LineChart, FlowDonut } from "./Charts";
import "./dashboard.css";
const navIcons = [
  House,
  Video,
  Layers,
  ChartNoAxesCombined,
  FileText,
  MapPin,
  MapPinned,
  Bell,
  Settings,
];
const nav = [
  ["home", "Обзор", "⌂"],
  ["cameras", "Камеры", "▣"],
  ["zones", "Зоны и геометрия", "▱"],
  ["analytics", "Аналитика", "▥"],
  ["reports", "Отчёты", "↗"],
  ["map", "Карта", "♧"],
  ["coverage", "Карта покрытия", ""],
  ["events", "События", "♧"],
  ["system", "Система", "⚙"],
];
function Card({
  title,
  children,
  className = "",
}: {
  title: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"panel " + className}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}
function Stat({
  title,
  value,
  unit = "",
  tone = "blue",
  detail,
}: {
  title: string;
  value: string;
  unit?: string;
  tone?: string;
  detail?: string;
}) {
  return (
    <section className={"stat " + tone}>
      <span className="stat-icon">
        {tone === "green" ? (
          <Users size={25} />
        ) : tone === "purple" ? (
          <ShieldCheck size={25} />
        ) : (
          <Layers size={25} />
        )}
      </span>
      <div>
        <h3>{title}</h3>
        <strong>
          {value} <small>{unit}</small>
        </strong>
        {detail && <p>{detail}</p>}
      </div>
    </section>
  );
}
function Tabs({
  items,
  value,
  onChange,
}: {
  items: { id: string; label: string }[];
  value: string;
  onChange: (s: string) => void;
}) {
  return (
    <div className="tabs">
      {items.map((i) => (
        <button
          key={i.id}
          className={value === i.id ? "active" : ""}
          aria-pressed={value === i.id}
          onClick={() => onChange(i.id)}
        >
          {i.label}
        </button>
      ))}
    </div>
  );
}
const mapTabs = [
  { id: "density", label: "◉  Плотность" },
  { id: "flow", label: "⇄  Потоки" },
  { id: "congestion", label: "◴  Загруженность" },
];
function download(data: unknown, name: string) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function Preview({
  camera,
  showZone,
}: {
  camera: DashboardCamera;
  showZone: boolean;
}) {
  const [failed, setFailed] = useState(false);
  useEffect(
    () => setFailed(false),
    [camera.id, camera.streamUrl, camera.previewUrl],
  );
  return (
    <div className="camera-preview">
      {camera.streamUrl && !failed ? (
        <ProcessedVideo src={camera.streamUrl} onError={() => setFailed(true)} />
      ) : camera.previewUrl && !failed ? (
        <img
          src={camera.previewUrl}
          alt={"Превью " + camera.name}
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="signal-missing">
          ▣
          <strong>
            {failed ? "Источник недоступен" : "Видеопоток не подключён"}
          </strong>
          <span>Источник видео не подключён</span>
        </div>
      )}
      <div className="video-label">
        <b className={mode === "demo" ? "" : "live"}>
          {mode === "demo"
            ? "DEMO"
            : camera.streamUrl && !failed
              ? "LIVE"
              : "ПРЕВЬЮ"}
        </b>
        <span>{display(camera.fps)} FPS</span>
      </div>
      {showZone &&
        camera.zone &&
        (camera.previewUrl || camera.streamUrl) &&
        !failed && (
          <svg
            className="roi"
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            aria-label="Граница зоны анализа"
          >
            <polygon
              points={camera.zone.points
                .map((p) => `${p.x * 100},${p.y * 100}`)
                .join(" ")}
              fill="#72727244"
              stroke="#a0a0a0"
              strokeWidth=".4"
            />
            {camera.zone.points.map((p, i) => (
              <circle
                key={i}
                cx={p.x * 100}
                cy={p.y * 100}
                r=".65"
                fill="#d8d8d8"
              />
            ))}
          </svg>
        )}
      <span className="preview-caption">
        {mode === "demo"
          ? "Демонстрационное изображение"
          : "Данные выбранной камеры"}
      </span>
    </div>
  );
}
export default function DashboardApp() {
  const { theme, toggleTheme } = useTheme();
  const [page, setPage] = useState(() => new URLSearchParams(window.location.search).get("page") === "coverage" ? "coverage" : "home"),
    [selected, setSelected] = useState<string | null>(null),
    [date, setDate] = useState(new Date().toISOString().slice(0, 10)),
    [minutes, setMinutes] = useState(15),
    [metric, setMetric] = useState<Metric>("density"),
    [chart, setChart] = useState("flow"),
    [cameraChart, setCameraChart] = useState("people"),
    [filter, setFilter] = useState("all"),
    [data, setData] = useState(emptyDashboard),
    [loading, setLoading] = useState(true),
    [error, setError] = useState<string | null>(null),
    [warning, setWarning] = useState<string | null>(null),
    [refresh, setRefresh] = useState(0),
    [showZone, setShowZone] = useState(true),
    [search, setSearch] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      setLoading(true);
      try {
        const result = await loadDashboard(
          { date, minutes, cameraId: selected ?? undefined },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setData(result.data);
          setWarning(result.warning);
          setError(null);
        }
      } catch (e) {
        if (!controller.signal.aborted)
          setError(e instanceof Error ? e.message : "Ошибка загрузки");
      } finally {
        pending = false;
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    const timer = setInterval(() => void load(), 15000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [date, minutes, refresh, selected]);
  const camera = data.cameras.find((c) => c.id === selected) ?? data.cameras[0];
  const online = data.cameras.filter((c) => c.status === "online").length;
  const navigate = (p: string) => {
    setPage(p);
    if (p === "cameras" && !selected) setSelected(data.cameras[0]?.id ?? null);
  };
  const openCamera = (id: string) => {
    setSelected(id);
    setPage("cameras");
  };
  const events = (
    <div className="event-table">
      <table>
        <thead>
          <tr>
            <th>Время</th>
            <th>Камера</th>
            <th>Событие</th>
            <th>Детали</th>
          </tr>
        </thead>
        <tbody>
          {data.events.map((e) => (
            <tr key={e.id} onClick={() => openCamera(e.cameraId)}>
              <td>
                {new Date(e.timestamp).toLocaleTimeString("ru-RU", {
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </td>
              <td>
                <button
                  className="text-button"
                  onClick={() => openCamera(e.cameraId)}
                >
                  {e.cameraId}
                </button>
              </td>
              <td className={e.severity}>{e.type}</td>
              <td>{e.message}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!data.events.length && (
        <div className="no-data">Нет данных о событиях</div>
      )}
    </div>
  );
  const map = (
    <div className="map-panel">
      <CityMap
        cameras={data.cameras}
        sectors={data.sectors}
        metric={metric}
        onCamera={openCamera}
      />
      <div className="map-tabs">
        <Tabs
          items={mapTabs}
          value={metric}
          onChange={(v) => setMetric(v as Metric)}
        />
      </div>
    </div>
  );
  const geometry = camera?.zone;
  const geometryCard = (
    <Card title="▱  Геометрия зоны" className="geometry-card">
      {geometry ? (
        <>
          <p className="geometry-meta">
            Версия: {display(geometry.version)} ·{" "}
            {geometry.method ?? "Метод не указан"}
          </p>
          <svg
            className="geometry-grid"
            viewBox="0 0 240 100"
            aria-label="Форма зоны"
          >
            <defs>
              <pattern
                id="grid"
                width="10"
                height="10"
                patternUnits="userSpaceOnUse"
              >
                <path
                  d="M10 0H0V10"
                  fill="none"
                  stroke="#2f2f2f"
                  strokeWidth=".5"
                />
              </pattern>
            </defs>
            <rect width="240" height="100" fill="url(#grid)" />
            <polygon
              points={geometry.points
                .map((p) => `${p.x * 190 + 20},${p.y * 85}`)
                .join(" ")}
              fill="#5f5f5f3d"
              stroke="#969696"
              strokeWidth="1.5"
            />
          </svg>
          <dl>
            <div>
              <dt>↔ Длина</dt>
              <dd>{display(geometry.length, 1)} м</dd>
            </div>
            <div>
              <dt>↕ Ширина (ср.)</dt>
              <dd>{display(geometry.width, 1)} м</dd>
            </div>
            <div>
              <dt>▧ Площадь (полезная)</dt>
              <dd>{display(geometry.area, 1)} м²</dd>
            </div>
            <div>
              <dt>◎ Достоверность</dt>
              <dd>{display(geometry.confidence, 2)}</dd>
            </div>
          </dl>
        </>
      ) : (
        <div className="no-data">Геометрия не получена</div>
      )}
    </Card>
  );
  return (
    <div className="dashboard-shell">
      <a className="skip-link" href="#dashboard-main">
        Перейти к содержимому
      </a>
      <aside className="navigation">
        <a
          className="brand"
          href="#"
          onClick={(e) => {
            e.preventDefault();
            navigate("home");
          }}
        >
          <span className="brand-icon">
            <Scan size={32} />
          </span>
          <div>
            <b>CityLens</b>
            <small>Аналитика пешеходных потоков</small>
          </div>
        </a>
        <nav aria-label="Разделы CityLens">
          {nav.map(([id, label], index) => (
            <button
              key={id}
              className={page === id ? "active" : ""}
              aria-current={page === id ? "page" : undefined}
              onClick={() => navigate(id)}
            >
              <span>
                {(() => {
                  const Icon = navIcons[index];
                  return <Icon size={19} />;
                })()}
              </span>
              {label}
              {id === "cameras" && <em>{data.cameras.length}</em>}
              {id === "events" && data.events.length > 0 && (
                <em>{data.events.length}</em>
              )}
            </button>
          ))}
        </nav>
        {page === "cameras" ? (
          <div className="mini-card">
            <strong>Загруженность города</strong>
            <CityMap
              cameras={[]}
              sectors={data.sectors}
              metric="congestion"
              onCamera={openCamera}
              mini
            />
            <div className="spectrum" aria-hidden="true">
              {[0, 1, 2, 3, 4].map((level) => (
                <i key={level} />
              ))}
            </div>
            <div className="legend-values">
              <span>Низкая</span>
              <span>Высокая</span>
            </div>
          </div>
        ) : (
          <div className="skyline" aria-hidden="true">
            <i />
            <i />
            <i />
            <i />
            <i />
            <i />
            <i />
          </div>
        )}
        <div className="nav-status">
          <i className={error ? "bad" : ""} />
          {mode === "demo"
            ? "Демо-режим"
            : error
              ? "Нет связи с API"
              : "API подключён"}
          <small>v0.2.0</small>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div>
            <h1>
              {page === "home"
                ? "Городская аналитика"
                : page === "cameras"
                  ? "Камеры › " + (camera?.name ?? "Нет камер")
                  : nav.find((n) => n[0] === page)?.[1]}
            </h1>
            <p>
              {page === "home"
                ? "Пешеходные потоки • Зоны • Загруженность"
                : page === "coverage"
                  ? "Инфраструктура • Слепые зоны • Резервирование"
                : mode === "demo"
                  ? "Демонстрационные данные"
                  : "Данные CityLens API"}
            </p>
          </div>
          <div className="top-actions">
            <button
              type="button"
              className="theme-toggle"
              onClick={toggleTheme}
              aria-label={
                theme === "dark"
                  ? "Включить светлую тему"
                  : "Включить тёмную тему"
              }
              title={theme === "dark" ? "Светлая тема" : "Тёмная тема"}
            >
              {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
            </button>
            {page !== "coverage" && <><input
              aria-label="Дата аналитики"
              type="date"
              value={date}
              onChange={(e) => setDate(e.target.value)}
            />
            <select
              aria-label="Период"
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
            >
              <option value={15}>Последние 15 минут</option>
              <option value={60}>Последний час</option>
              <option value={1440}>За сегодня</option>
            </select></>}
            <span className={"system-pill " + (error ? "failed" : "")}>
              ●{" "}
              {page === "coverage" ? "Coverage Engine" : mode === "demo"
                ? "Демонстрация"
                : loading
                  ? "Обновление…"
                  : error
                    ? "Ошибка API"
                    : "Данные получены"}
            </span>
            <button
              className="avatar"
              onClick={() => navigate("system")}
              aria-label="Состояние системы"
            >
              CL
            </button>
          </div>
        </header>
        <main
          id="dashboard-main"
          tabIndex={-1}
          className="dashboard-content"
          aria-busy={page === "coverage" ? undefined : loading}
        >
          <span className="sr-only" role="status">
            {loading
              ? "Загрузка данных"
              : error
                ? "Не удалось обновить данные"
                : "Данные обновлены"}
          </span>
          {page !== "coverage" && error && (
            <div className="error-banner" role="alert">
              {error}{" "}
              {data.timestamp && "Показаны последние полученные данные."}
              <button onClick={() => setRefresh((v) => v + 1)}>
                Повторить
              </button>
            </div>
          )}
          {page !== "coverage" && warning && (
            <details className="warning-banner">
              <summary>Ограничения источника данных</summary>
              {warning}
            </details>
          )}
          {page !== "coverage" && (mode === "demo" || data.synthetic) && (
            <div className="demo-banner">
              DEMO · Камеры, территории и показатели синтетические{" "}
              {data.synthetic ? "· Получены из backend MOCK" : ""}
            </div>
          )}
          {page === "coverage" && <CoveragePage />}
          {(page === "home" || page === "analytics") && (
            <>
              <div className="overview-top">
                {map}
                <div className="kpi-stack">
                  <Stat
                    title="Активные камеры"
                    value={String(online)}
                    unit={"/ " + data.cameras.length}
                    detail="Подключено к системе"
                  />
                  <Stat
                    title="Люди сегодня"
                    value={display(data.summary.peopleToday)}
                    tone="green"
                    detail={
                      mode === "demo"
                        ? "Демонстрационные данные"
                        : "По данным backend"
                    }
                  />
                  <Stat
                    title="Средняя плотность"
                    value={display(data.summary.averageDensity, 2)}
                    unit="чел./м²"
                  />
                  <Card title="ϟ  Состояние системы" className="health-card">
                    <strong>
                      {data.services.length &&
                      data.services.every((s) => s.status === "online")
                        ? "В норме"
                        : "Нет данных о состоянии системы"}
                    </strong>
                    <div className="service-grid">
                      {data.services.map((s) => (
                        <span key={s.name} className={s.status}>
                          ✓ {s.name}
                        </span>
                      ))}
                    </div>
                  </Card>
                </div>
              </div>
              <div className="overview-bottom">
                <Card title="Динамика пешеходного потока">
                  <div className="chart-controls">
                    <Tabs
                      items={[
                        { id: "flow", label: "Поток (чел./мин)" },
                        { id: "density", label: "Плотность (чел./м²)" },
                        { id: "congestion", label: "Загруженность (0–10)" },
                      ]}
                      value={chart}
                      onChange={setChart}
                    />
                    <select
                      aria-label="Камера для графика"
                      value={filter}
                      onChange={(e) => {
                        setFilter(e.target.value);
                        if (e.target.value !== "all")
                          setSelected(e.target.value);
                      }}
                    >
                      <option value="all">Весь город</option>
                      {data.cameras.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <LineChart
                    samples={
                      filter === "all"
                        ? data.history
                        : (data.cameras.find((c) => c.id === filter)?.history ??
                          [])
                    }
                    field={chart as Metric}
                  />
                </Card>
                <Card title="Последние события">
                  <button
                    className="all-events"
                    onClick={() => navigate("events")}
                  >
                    Все события →
                  </button>
                  {events}
                </Card>
              </div>
            </>
          )}
          {page === "map" && <div className="large-map">{map}</div>}
          {page === "cameras" && (
            <>
              {data.cameras.length > 0 && (
                <div className="camera-heading">
                  <span className="camera-badge">▣</span>
                  <div>
                    <select
                      aria-label="Выбрать камеру"
                      className="camera-select"
                      value={camera.id}
                      onChange={(e) => setSelected(e.target.value)}
                    >
                      {data.cameras.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                        </option>
                      ))}
                    </select>
                    <span className={"status-tag " + camera.status}>
                      {camera.status === "online"
                        ? "Онлайн"
                        : camera.status === "offline"
                          ? "Офлайн"
                          : "Нет статуса"}
                    </span>
                    <p>
                      {camera.address} |{" "}
                      {camera.location
                        ? `${camera.location.latitude.toFixed(4)}° N, ${camera.location.longitude.toFixed(4)}° E`
                        : "Координаты отсутствуют"}{" "}
                      | {camera.zone?.name ?? "Зона не задана"}
                    </p>
                  </div>
                  <button
                    className="export"
                    onClick={() => download(camera, camera.id + "-report.json")}
                  >
                    ↓ Скачать отчёт
                  </button>
                </div>
              )}
              {camera ? (
                <>
                  <div className="camera-top">
                    <div className="video-panel">
                      <Preview camera={camera} showZone={showZone} />
                      <div className="video-tools">
                        <span>
                          {camera.streamUrl ? "Медиапоток" : "Статичное превью"}
                        </span>
                        <button
                          onClick={() => setShowZone((v) => !v)}
                          aria-pressed={showZone}
                        >
                          {showZone ? "◉ Скрыть зону" : "◎ Показать зону"}
                        </button>
                        <button
                          onClick={() => {
                            const node = document.querySelector(".video-panel");
                            if (document.fullscreenElement)
                              void document.exitFullscreen();
                            else if (node)
                              void node
                                .requestFullscreen()
                                .catch(() =>
                                  setError("Полноэкранный режим недоступен"),
                                );
                          }}
                          aria-label="Полноэкранный просмотр"
                        >
                          ⛶
                        </button>
                      </div>
                    </div>
                    <div className="camera-metrics">
                      <Stat
                        title="Людей в зоне"
                        value={display(camera.people)}
                        detail={"За " + minutes + " мин."}
                      />
                      <Stat
                        title="Пересечения линии"
                        value={display(
                          camera.entries === null || camera.exits === null
                            ? (
                                camera as DashboardCamera & {
                                  crossings?: number | null;
                                }
                              ).crossings
                            : camera.entries + camera.exits,
                        )}
                        tone="purple"
                      />
                      <Stat
                        title="Плотность"
                        value={display(camera.density, 2)}
                        unit="чел./м²"
                        tone="amber"
                      />
                      <Stat
                        title="Качество данных"
                        value={
                          camera.quality === null
                            ? ({
                                valid: "Достоверные",
                                degraded: "Снижено",
                                unavailable: "Нет данных",
                              }[camera.dataQuality ?? "unavailable"] ?? "—")
                            : display(camera.quality, 2)
                        }
                        tone="purple"
                        detail={
                          camera.quality === null
                            ? "Нет оценки качества"
                            : camera.quality > 0.85
                              ? "Отличное"
                              : "Требует внимания"
                        }
                      />
                    </div>
                    {geometryCard}
                  </div>
                  <div className="camera-bottom">
                    <Card title="⌁  Заполняемость зоны">
                      <Tabs
                        items={[
                          { id: "people", label: "Людей в зоне" },
                          { id: "density", label: "Плотность" },
                          { id: "flow", label: "Поток" },
                        ]}
                        value={cameraChart}
                        onChange={setCameraChart}
                      />
                      <LineChart
                        samples={camera.history}
                        field={cameraChart as "people" | "density" | "flow"}
                      />
                    </Card>
                    <Card title={"▥  Структура потока (" + minutes + " мин)"}>
                      <FlowDonut
                        entries={camera.entries}
                        exits={camera.exits}
                      />
                    </Card>
                  </div>
                </>
              ) : (
                <div className="no-data">
                  {loading ? "Загрузка камер…" : "Камеры не найдены"}
                </div>
              )}
            </>
          )}
          {page === "zones" && (
            <>
              <div className="section-heading">
                <h2>Зоны и геометрия</h2>
                <select
                  aria-label="Камера зоны"
                  value={camera?.id ?? ""}
                  onChange={(e) => setSelected(e.target.value)}
                >
                  {data.cameras.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="zones-layout">
                {geometryCard}
                <div className="large-map">{map}</div>
              </div>
            </>
          )}
          {page === "events" && <Card title="Журнал событий">{events}</Card>}
          {page === "reports" && <ReportsPanel />}
          {page === "reports" && (
            <Card title="Отчёт за выбранную дату">
              <p>Экспорт полученных измерений и состояния источников в JSON.</p>
              <button
                className="export"
                onClick={() => download(data, "citylens-" + date + ".json")}
              >
                ↓ Скачать отчёт
              </button>
              <p className="muted">
                {mode === "demo"
                  ? "Экспорт содержит синтетические данные."
                  : "В отчёт входят только полученные данные."}
              </p>
            </Card>
          )}
          {page === "system" && (
            <Card title="Система и подключение">
              <dl className="system-details">
                <div>
                  <dt>Источник</dt>
                  <dd>
                    {mode === "demo" ? "Демонстрационный набор" : "Backend API"}
                  </dd>
                </div>
                <div>
                  <dt>Последнее обновление</dt>
                  <dd>
                    {data.timestamp
                      ? new Date(data.timestamp).toLocaleString("ru-RU")
                      : "Нет данных"}
                  </dd>
                </div>
                {data.services.map((s) => (
                  <div key={s.name}>
                    <dt>{s.name}</dt>
                    <dd>{s.status}</dd>
                  </div>
                ))}
              </dl>
              <button onClick={() => setRefresh((v) => v + 1)}>
                Обновить данные
              </button>
            </Card>
          )}
          {page === "cameras" && (
            <div className="camera-list">
              <input
                placeholder="Найти камеру…"
                aria-label="Поиск камер"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
              {data.cameras
                .filter((c) =>
                  (c.name + " " + c.address)
                    .toLowerCase()
                    .includes(search.toLowerCase()),
                )
                .map((c) => (
                  <button
                    key={c.id}
                    onClick={() => openCamera(c.id)}
                    className={c.id === camera?.id ? "active" : ""}
                  >
                    <i className={c.status} />
                    {c.name}
                  </button>
                ))}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
