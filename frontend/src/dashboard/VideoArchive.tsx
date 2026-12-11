import { useEffect, useMemo, useRef, useState } from 'react';
import type { MouseEvent } from 'react';
import { mediaUrl } from './client';
import {
  clock, fmt, getVideo, listVideos, saveLayout, STAGES, STATUS,
  type Layout, type Point, type VideoJob, type VideoSeries,
} from './videos';
import './videos.css';

const LIST_REFRESH_MS = 5000;
const VISIBILITY: Record<string, string> = { good: 'Хорошая', fair: 'Удовлетворительная', poor: 'Плохая', unknown: 'Нет данных' };

type Detail = VideoJob & { series?: VideoSeries | null };

/** «Архив»: every uploaded or imported video with its status and final statistics. */
export function VideoArchive({ selected, onSelect }: { selected: string | null; onSelect: (id: string) => void }) {
  const [items, setItems] = useState<VideoJob[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      try {
        const result = await listVideos(controller.signal);
        setItems(result.items); setError(null);
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Архив недоступен');
      } finally { if (!controller.signal.aborted) setLoaded(true); }
    };
    void load();
    const timer = setInterval(() => void load(), LIST_REFRESH_MS);
    return () => { controller.abort(); clearInterval(timer); };
  }, []);
  const active = selected ?? items[0]?.id ?? null;
  const activeJob = items.find(i => i.id === active);
  return <div className="video-archive">
    <section className="panel video-list" aria-label="Обработанные видео">
      <h2>Архив видео</h2>
      {error && <p className="video-error" role="alert">{error}</p>}
      {loaded && !items.length && !error && <p className="muted">Архив пуст. Загрузите видео в разделе «Система».</p>}
      <ul>
        {items.map(item => <li key={item.id}>
          <button type="button" className={item.id === active ? 'video-row active' : 'video-row'} onClick={() => onSelect(item.id)}>
            <span className="video-row-title">{item.title}</span>
            <span className={`video-status ${item.status}`}>{STATUS[item.status]}{item.status === 'processing' ? ` ${Math.round(item.progress * 100)}%` : ''}</span>
            <span className="video-row-meta">
              {item.created_at ? new Date(item.created_at).toLocaleString('ru-RU') : ''} · {clock(item.duration_sec)}
              {item.origin === 'import' ? ' · архив организаторов' : ''}
            </span>
            {item.headline && <span className="video-row-meta">
              в зоне {fmt(item.headline.people_mean)} · пересечений {fmt(item.headline.crossings, 0)} · оценка {fmt(item.headline.occupancy_score, 0)}
            </span>}
          </button>
        </li>)}
      </ul>
    </section>
    {active ? <VideoResult key={`${active}:${activeJob?.status}:${activeJob?.stage}:${Math.round((activeJob?.progress ?? 0) * 20)}:${activeJob?.finished_at ?? ''}`} id={active} /> : <section className="panel video-result"><p className="muted">Выберите видео из списка.</p></section>}
  </div>;
}

function Kpi({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return <div className="video-kpi"><strong>{value}</strong><span>{label}</span>{hint && <small>{hint}</small>}</div>;
}

export function VideoResult({ id }: { id: string }) {
  const [video, setVideo] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [time, setTime] = useState(0);
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    getVideo(id, controller.signal).then(setVideo).catch(e => {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : 'Видео недоступно');
    });
    return () => controller.abort();
  }, [id]);
  if (error) return <section className="panel video-result"><p className="video-error" role="alert">{error}</p></section>;
  if (!video) return <section className="panel video-result"><p className="muted">Загрузка…</p></section>;
  if (video.status !== 'completed') {
    const note = video.status === 'failed' ? video.error : video.queue?.reason ?? STAGES[video.stage] ?? video.stage;
    return <section className="panel video-result"><h2>{video.title}</h2>
      <p className={video.status === 'failed' ? 'video-error' : 'muted'}>{STATUS[video.status]}: {note}</p>
      {video.status === 'processing' && <progress max={1} value={video.progress} aria-label="Прогресс обработки" />}
    </section>;
  }
  const h = video.headline;
  const summary = video.summary;
  const zone = summary?.zones.find(z => z.zone_id === h?.zone_id) ?? summary?.zones[0];
  const src = mediaUrl(video.media?.video);
  const metric = zone?.geometry_quality === 'valid';
  return <section className="panel video-result">
    <h2>{video.title}</h2>
    <div className="video-kpis">
      <Kpi label="Людей в зоне (среднее)" value={fmt(h?.people_mean)} hint={`макс. ${fmt(h?.people_max, 0)}`} />
      <Kpi label="Пересечений линии" value={fmt(h?.crossings, 0)} hint={zone ? `→ ${zone.crossings_forward} · ← ${zone.crossings_backward}` : undefined} />
      <Kpi label="Плотность, чел/м²" value={fmt(h?.density_mean_per_m2, 2)} hint={metric ? `макс. ${fmt(h?.density_max_per_m2, 2)}` : 'нет метрической калибровки'} />
      <Kpi label="Оценка загруженности 1–10" value={fmt(h?.occupancy_score, 0)} hint={h?.occupancy_score == null ? 'нужна калибровка' : undefined} />
    </div>
    {editing && video.layout
      ? <LayoutEditor id={video.id} initial={video.layout} preview={mediaUrl(video.media?.preview)}
          aspect={video.probe?.width && video.probe?.height ? video.probe.width / video.probe.height : 16 / 9} onDone={() => setEditing(false)} />
      : <div className="video-stage">
        {src ? <video src={src} controls preload="metadata" poster={mediaUrl(video.media?.preview) ?? undefined}
          onTimeUpdate={e => setTime(e.currentTarget.currentTime)} /> : <p className="muted">Видео недоступно.</p>}
      </div>}
    {video.series && zone && <SeriesStrip series={video.series} zoneId={zone.zone_id ?? ''} time={time} />}
    <dl className="video-facts">
      <div><dt>Интенсивность</dt><dd>{fmt(zone?.flow_per_min)} чел/мин{zone?.flow_per_min_per_m != null ? ` · ${fmt(zone.flow_per_min_per_m)} чел/мин/м` : ''}</dd></div>
      <div><dt>Полезная площадь</dt><dd>{fmt(summary?.usable_area_m2)} м²</dd></div>
      <div><dt>Длина × ширина</dt><dd>{fmt(zone?.length_m)} × {fmt(zone?.width_m)} м</dd></div>
      <div><dt>Качество видимости</dt><dd>{VISIBILITY[summary?.visibility?.label ?? 'unknown']}{summary?.visibility?.healthy_share != null ? ` (${Math.round(summary.visibility.healthy_share * 100)}% времени)` : ''}</dd></div>
      <div><dt>Наблюдалось</dt><dd>{clock(summary?.observed_duration_sec)} из {clock(video.duration_sec)}</dd></div>
      <div><dt>Зоны</dt><dd>{video.layout_source === 'manual' ? 'ручная разметка' : video.layout_source === 'import' ? 'из архива' : 'автоматически'}</dd></div>
    </dl>
    {!metric && <p className="muted">Метрическая калибровка недоступна: площадь, плотность и оценка 1–10 не рассчитываются (N/A).</p>}
    {video.editable_layout && !editing && <button type="button" className="export" onClick={() => setEditing(true)}>Уточнить зоны и линии</button>}
  </section>;
}

function SeriesStrip({ series, zoneId, time }: { series: VideoSeries; zoneId: string; time: number }) {
  const people = series.zones[zoneId]?.people ?? [];
  const peak = Math.max(1, ...people.map(v => v ?? 0));
  const end = series.t.length ? series.t[series.t.length - 1] + 1 : 1;
  const index = Math.max(0, series.t.findIndex(t => t > time) - 1);
  const now = people[index];
  const path = people.map((v, i) => `${i ? 'L' : 'M'}${(series.t[i] / end) * 100},${v == null ? 40 : 40 - (v / peak) * 36}`).join(' ');
  return <div className="video-series" aria-label="Людей в зоне по времени">
    <svg viewBox="0 0 100 40" preserveAspectRatio="none"><path d={path} /><line x1={(time / end) * 100} x2={(time / end) * 100} y1={0} y2={40} /></svg>
    <span>{clock(time)}: в зоне {fmt(now)} · пересечений {series.crossings_cumulative[index] ?? 0}</span>
  </div>;
}

type Mode = 'zone' | 'line';

type EditorProps = { id: string; initial: Layout; preview: string | null; aspect: number; onDone: () => void };

function LayoutEditor({ id, initial, preview, aspect, onDone }: EditorProps) {
  const [layout, setLayout] = useState<Layout>(initial);
  const [mode, setMode] = useState<Mode>('zone');
  const [draft, setDraft] = useState<Point[]>([]);
  const [status, setStatus] = useState('');
  const svg = useRef<SVGSVGElement>(null);
  const pt = (e: MouseEvent<SVGSVGElement>): Point => {
    const r = e.currentTarget.getBoundingClientRect();
    const clamp = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 1e4) / 1e4;
    return [clamp((e.clientX - r.left) / r.width), clamp((e.clientY - r.top) / r.height)];
  };
  const click = (e: MouseEvent<SVGSVGElement>) => {
    const next = [...draft, pt(e)];
    if (mode === 'line' && next.length === 2) {
      const zoneId = layout.zones[layout.zones.length - 1]?.id ?? null;
      setLayout({ ...layout, lines: [...layout.lines, { id: `line-${layout.lines.length + 1}`, name: `Линия ${layout.lines.length + 1}`, zone_id: zoneId, a: next[0], b: next[1] }] });
      setDraft([]);
    } else setDraft(next);
  };
  const closeZone = () => {
    if (draft.length < 3) return;
    const n = layout.zones.length + 1;
    setLayout({ ...layout, zones: [...layout.zones, { id: `zone-m${n}`, name: `Зона ${n}`, points: draft }] });
    setDraft([]);
  };
  const save = async () => {
    try { setStatus('Сохранение…'); await saveLayout(id, layout); setStatus('Разметка сохранена, видео поставлено на пересчёт.'); setTimeout(onDone, 1500); }
    catch (e) { setStatus(e instanceof Error ? e.message : 'Не удалось сохранить разметку'); }
  };
  const poly = (points: Point[]) => points.map(p => `${p[0] * 100},${p[1] * 100}`).join(' ');
  const hint = useMemo(() => mode === 'zone' ? 'Щёлкайте по кадру, чтобы обвести зону, затем «Замкнуть зону».' : 'Два щелчка задают контрольную линию.', [mode]);
  return <div className="layout-editor">
    <svg ref={svg} viewBox="0 0 100 100" preserveAspectRatio="none" onClick={click} role="img" aria-label="Редактор зон"
      style={{ aspectRatio: String(aspect), backgroundImage: preview ? `url("${preview}")` : undefined }}>
      {layout.zones.map(z => <polygon key={z.id} points={poly(z.points)} className="zone" />)}
      {layout.lines.map(l => <line key={l.id} x1={l.a[0] * 100} y1={l.a[1] * 100} x2={l.b[0] * 100} y2={l.b[1] * 100} className="cline" />)}
      {draft.length > 0 && <polyline points={poly(draft)} className="draft" />}
    </svg>
    <div className="layout-tools">
      <span>{hint}</span>
      <button type="button" onClick={() => { setMode('zone'); setDraft([]); }} aria-pressed={mode === 'zone'}>Зона</button>
      <button type="button" onClick={() => { setMode('line'); setDraft([]); }} aria-pressed={mode === 'line'}>Линия</button>
      {mode === 'zone' && <button type="button" onClick={closeZone} disabled={draft.length < 3}>Замкнуть зону</button>}
      <button type="button" onClick={() => { setLayout({ zones: [], lines: [] }); setDraft([]); }}>Очистить</button>
      <button type="button" onClick={() => void save()} disabled={!layout.zones.length}>Сохранить и пересчитать</button>
      <button type="button" onClick={onDone}>Отмена</button>
      {status && <span role="status">{status}</span>}
    </div>
  </div>;
}
