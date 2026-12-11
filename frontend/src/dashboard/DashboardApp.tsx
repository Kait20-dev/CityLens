import { clockTime, MOSCOW, moscowToday } from "../moscowTime";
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
  Archive,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import CoveragePage from "../coverage/CoveragePage";
import { TimelineBar } from "../timeline/TimelineBar";
import { useTimeline } from "../timeline/useTimeline";
import { applyFrame, cameraScores } from "../timeline/model";
import type { ReactNode } from "react";
import { loadDashboard, mode } from "./api";
import {
  emptyDashboard,
  display,
  type DashboardCamera,
  type Metric,
} from "./model";
import { CityMap } from "./CityMap";
import { demoSectors } from "./demo";
import { ExampleReading } from "./ExampleReading";
import { LineChart, FlowDonut } from "./Charts";
import { CameraPlayer } from "./CameraPlayer";
import { CameraEvidence } from "./CameraEvidence";
import { ArchiveMaterials } from "./ArchiveMaterials";
import { ReportsPanel } from "./ReportsPanel";
import { OperatorSession } from "./OperatorSession";
import { VIDEO_API, VideoUpload, type VideoJob } from "./VideoUpload";
import { apiJSON } from "./client";
import "./dashboard.css";
import "./polish.css";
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
  Archive,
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
  ["archive", "Архив", "▣"],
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
  example,
}: {
  title: string;
  value: string;
  unit?: string;
  tone?: string;
  detail?: string;
  example?: string;
}) {
  return (
    <section className={"stat " + tone + (value === "Нет данных" ? " missing" : "")}>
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
          {value === "Нет данных" && example != null
            ? <ExampleReading example={example + (unit ? " " + unit : "")} />
            : <>{value} {value !== "Нет данных" && <small>{unit}</small>}</>}
        </strong>
        {detail && (value !== "Нет данных" || example == null) && <p>{detail}</p>}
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
export default function DashboardApp() {
  const { theme, toggleTheme } = useTheme();
  const [zoneId, setZoneId] = useState<string>();
  const [page, setPage] = useState(() => { const initial = new URLSearchParams(window.location.search).get("page"); return nav.some(([id]) => id === initial) ? initial! : "home"; }),
    [selected, setSelected] = useState<string | null>(null),
    [date, setDate] = useState(moscowToday),
    [minutes, setMinutes] = useState(15),
    [metric, setMetric] = useState<Metric>("density"),
    [chart, setChart] = useState(mode === "api" ? "crossings" : "flow"),
    [cameraChart, setCameraChart] = useState("people"),
    [filter, setFilter] = useState("all"),
    [data, setData] = useState(emptyDashboard),
    [loading, setLoading] = useState(true),
    [error, setError] = useState<string | null>(null),
    [warning, setWarning] = useState<string | null>(null),
    [refresh, setRefresh] = useState(0),
    [search, setSearch] = useState("");
  const [uploadId, setUploadId] = useState(() => sessionStorage.getItem("citylens-video-job"));
  const [uploadJob, setUploadJob] = useState<VideoJob | null>(null);
  useEffect(() => {
    if (!uploadId || mode === "demo") return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const job = await apiJSON(VIDEO_API + "/" + uploadId, { signal: controller.signal }) as VideoJob;
        if (controller.signal.aborted) return;
        setUploadJob(job);
        if (job.status === "completed" || job.status === "failed") {
          sessionStorage.removeItem("citylens-video-job");
          setUploadId(null);
          if (job.status === "completed") setPage("archive");
          return;
        }
      } catch {
        // A temporary network error or expired operator session can recover.
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void check(), 5_000);
    }
    void check();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [uploadId]);
  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      setLoading(true);
      try {
        const result = await loadDashboard(
          { date, minutes, cameraId: selected ?? undefined, zoneId },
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
  }, [date, minutes, refresh, selected, zoneId]);
  const camera = data.cameras.find((c) => c.id === selected) ?? data.cameras[0];
  const online = data.cameras.filter((c) => c.status === "online").length;
  const cameraIds = useMemo(() => data.cameras.map((c) => c.id), [data.cameras]);
  const timeline = useTimeline({
    date,
    sectors: data.sectors,
    cameraIds,
    enabled: page === "home",
  });
  // The timeline lives on the overview only; other pages keep the live snapshot.
  const frame = page === "home" ? timeline.frame : null;
  const illustrativeMap = mode === "api" && data.sectors.length === 0;
  const examples = useMemo(() => demoSectors(date + "T12:00:00Z"), [date]);
  const mapSectors = useMemo(() => illustrativeMap ? examples :
    frame ? applyFrame(data.sectors, frame) : data.sectors, [illustrativeMap, examples, frame, data.sectors]);
  const cameraLoad = useMemo(
    () => (frame ? cameraScores(frame, cameraIds, metric) : undefined),
    [frame, cameraIds, metric],
  );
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
          {(page === "events" ? data.events : data.events.slice(0, 5)).map((e) => (
            <tr key={e.id} onClick={() => openCamera(e.cameraId)}>
              <td>
                {new Date(e.timestamp).toLocaleTimeString("ru-RU", { timeZone: MOSCOW,
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </td>
              <td>
                <button
                  className="text-button"
                  onClick={() => openCamera(e.cameraId)}
                >
                  {data.cameras.find(item => item.id === e.cameraId)?.name ?? e.cameraId}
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
        sectors={mapSectors}
        illustrative={illustrativeMap}
        metric={metric}
        onCamera={openCamera}
        cameraLoad={cameraLoad}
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
  const geometry = camera && (camera.zone ?? {
    id: "example", name: "Учебная зона", points: [{x:.2,y:.2},{x:.8,y:.2},{x:.8,y:.8},{x:.2,y:.8}],
    length:null, width:null, area:null, confidence:null, version:null, method:null, dataQuality:null, uncertainty:null,
  });
  const exampleDensity = (camera?.people ?? 8) / (geometry?.area && geometry.area > 0 ? geometry.area : 60);
  const geometryCard = (
    <Card title="▱  Геометрия зоны" className="geometry-card">
      {camera?.zones && camera.zones.length > 1 && <label>Зона наблюдения
        <select aria-label="Зона наблюдения" value={camera.zone?.id ?? ""} onChange={event => setZoneId(event.target.value)}>
          {camera.zones.map(zone => <option key={zone.id} value={zone.id}>{zone.name}</option>)}
        </select>
      </label>}
      {geometry ? (
        <>
          <p className="geometry-meta">
            {!camera?.zone && <>Учебный контур · </>}Версия <ExampleReading value={geometry.version} example="1" /> ·{" "}
            <ExampleReading value={geometry.method} example="Эталонный прямоугольник" />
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
              <dd><ExampleReading value={geometry.length != null ? display(geometry.length, 1) + " м" : null} example="20 м" /></dd>
            </div>
            <div>
              <dt>↕ Ширина (ср.)</dt>
              <dd><ExampleReading value={geometry.width != null ? display(geometry.width, 1) + " м" : null} example="3 м" /></dd>
            </div>
            <div>
              <dt>▧ Площадь (полезная)</dt>
              <dd><ExampleReading value={geometry.area != null ? display(geometry.area, 1) + " м²" : null} example="60 м²" /></dd>
            </div>
            <div>
              <dt>Статус достоверности</dt>
              <dd><ExampleReading value={{ valid: "Достоверная", degraded: "Ограниченная" }[geometry.dataQuality ?? ""]} example="Учебная калибровка" /></dd>
            </div>
            <div><dt>Метод калибровки</dt><dd><ExampleReading value={geometry.method} example="Эталонный прямоугольник" /></dd></div>
            <div><dt>Доверие к калибровке</dt><dd><ExampleReading value={geometry.confidence == null ? null : display(geometry.confidence * 100, 1) + " %"} example="88 %" /></dd></div>
            <div><dt>Относительная погрешность</dt><dd><ExampleReading value={geometry.uncertainty ? "−" + display(geometry.uncertainty.relativeMin * 100, 1) + " % / +" + display(geometry.uncertainty.relativeMax * 100, 1) + " %" : null} example="±10 %" /></dd></div>
          </dl>
          <p className="evidence-note">Метка «Демо» обозначает параметры учебной зоны. В выгрузку измерений входят только данные Backend.</p>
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
            <strong>{illustrativeMap ? "Москва · Демо" : "Загруженность города"}</strong>
            <CityMap
              cameras={[]}
              sectors={mapSectors}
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
            {page !== "coverage" && <><span title="Московское время · UTC+3">МСК</span><input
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
              <option value={1440}>За выбранные сутки</option>
            </select></>}
            <span className={"system-pill " + (error ? "failed" : "")}>
              ●{" "}
              {page === "coverage" ? "Coverage Engine" : mode === "demo"
                ? "Демонстрация"
                : loading
                  ? "Обновление…"
                  : error
                    ? "Ошибка API"
                    : data.timestamp ? "Данные получены" : "Ожидание API"}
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
                    title={mode === "demo" ? "Люди сегодня" : "Пик людей в зоне"}
                    value={display(mode === "demo" ? data.summary.peopleToday : data.summary.peakPeople)}
                    tone="green"
                    detail={
                      mode === "demo"
                        ? "Демонстрационные данные"
                        : data.summary.peak ? clockTime(data.summary.peak.timestamp) + " МСК · " + data.summary.peak.camera + " · " + data.summary.peak.zone
                        : "За выбранный период"
                    }
                  />
                  <Stat
                    title="Средняя плотность"
                    value={display(data.summary.averageDensity, 2)}
                    example="0,84"
                    unit="чел./м²"
                  />
                  <Card title="ϟ  Состояние системы" className="health-card">
                    <strong>
                      {error ? "Нет связи с Backend" : data.services.length &&
                      data.services.every((s) => s.status === "online")
                        ? "В норме"
                        : "Нет данных о состоянии системы"}
                    </strong>
                    <div className="service-grid">
                      {data.services.map((s) => (
                        <span key={s.name} className={s.status}>
                          {s.status === "online" ? "✓" : s.status === "offline" ? "×" : "?"} {s.name}
                        </span>
                      ))}
                    </div>
                  </Card>
                </div>
              </div>
              {page === "home" && <TimelineBar timeline={timeline} metric={metric} />}
              <div className="overview-bottom">
                <Card title="Динамика пешеходного потока">
                  <div className="chart-controls">
                    <Tabs
                      items={[
                        ...(mode === "api" ? [{ id: "crossings", label: "Пересечения" }] : []),
                        { id: "flow", label: "Поток (чел./мин)" },
                        { id: "density", label: "Плотность (чел./м²)" },
                        { id: "congestion", label: "Загруженность (1–10)" },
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
                    field={chart as Metric | "crossings"}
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
                        ? `${Math.abs(camera.location.latitude).toFixed(4)}° ${camera.location.latitude < 0 ? "S" : "N"}, ${Math.abs(camera.location.longitude).toFixed(4)}° ${camera.location.longitude < 0 ? "W" : "E"}`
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
                    <CameraPlayer key={camera.id} camera={camera} />
                    <div className="camera-metrics">
                      <Stat
                        title="Людей в зоне"
                        value={display(camera.people)}
                        example="8"
                        detail={camera.peopleContext === "current" ? "Текущее значение API" : camera.peopleContext === "mean" ? "Среднее за интервал" : camera.peopleContext === "unavailable" ? "Текущее значение не получено" : "Последнее в выбранном интервале"}
                      />
                      <Stat
                        title="Пересечения линий"
                        example="41"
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
                        example={display(exampleDensity, 2)}
                        unit="чел./м²"
                        tone="amber"
                      />
                      <Stat title="Загруженность" value={display(camera.congestion, 0)} example={String(Math.min(10, Math.max(1, Math.ceil(exampleDensity * 5))))} unit="/ 10" tone="purple" detail="Оценка Backend, 1–10" />
                    </div>
                    {geometryCard}
                  </div>
                  <CameraEvidence camera={camera} />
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
                    <Card title={"▥  Направления пересечений (" + minutes + " мин)"}>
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
          {page === "reports" && <Card title="Отчёты и авторизация"><ReportsPanel initialEnd={data.timestamp} /></Card>}
          {page === "reports" && (
            <Card title="Экспорт текущего среза">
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
              <OperatorSession />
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
                      ? new Date(data.timestamp).toLocaleString("ru-RU", { timeZone: MOSCOW })
                      : "Нет данных"}
                  </dd>
                </div>
                {data.services.map((s) => (
                  <div key={s.name}>
                    <dt>{error ? "Последнее известное: " : ""}{s.name}</dt>
                    <dd>{s.status}</dd>
                  </div>
                ))}
              </dl>
              <button onClick={() => setRefresh((v) => v + 1)}>
                Обновить данные
              </button>
              {mode !== "demo" && <VideoUpload job={uploadJob} onQueued={id => {
                sessionStorage.setItem("citylens-video-job", id);
                setUploadJob(null);
                setUploadId(id);
              }} />}
            </Card>
          )}
          {page === "archive" && (
            <Card title="Архив обработанных видео">
              <ArchiveMaterials key={uploadJob?.status === "completed" ? uploadJob.id : undefined}
                cameras={data.cameras} onCamera={openCamera} autoResult={uploadJob} />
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
