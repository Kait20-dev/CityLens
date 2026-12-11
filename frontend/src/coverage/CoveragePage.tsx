import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Expand, Minimize, RotateCcw, ShieldCheck, Layers, MapPinned, Video, AlertTriangle } from 'lucide-react';
import { fetchCoverage, parseCoverage } from './adapter';
import { CoverageMap, type CoverageSelection } from './CoverageMap';
import { layerDefinitions, snapshotFor, formatValue, type CoverageDataset, type CoverageCamera, type LayerId } from './model';
import './coverage.css';

const statusNames = { online: 'Работает', offline: 'Отключена', degraded: 'Ухудшенная видимость', unknown: 'Нет данных' };
const initialLayers = new Set<LayerId>(layerDefinitions.filter(item => item.id !== 'nominal').map(item => item.id));
function CameraDetails({ camera }: { camera: CoverageCamera }) {
  const fields: [string, number | null, string][] = [
    ['Высота установки', camera.height_m, 'м'], ['Азимут', camera.azimuth_deg, '°'], ['Наклон', camera.tilt_deg, '°'],
    ['Обзор по горизонтали', camera.horizontal_fov_deg, '°'], ['Обзор по вертикали', camera.vertical_fov_deg, '°'], ['Полезная дальность', camera.useful_range_m, 'м'],
    ['Номинальное покрытие', camera.nominal_area_m2, 'м²'], ['Фактическое покрытие', camera.actual_area_m2, 'м²'], ['Уникальное покрытие', camera.unique_area_m2, 'м²'],
    ['Резервируемая площадь', camera.redundant_area_m2, 'м²'], ['Потеря при отказе', camera.potential_loss_m2, 'м²'], ['Потеря покрытия', camera.potential_loss_pp, 'п.п.'],
  ];
  return <><div className="coverage-camera-title"><Video size={20} /><div><small>{camera.id}</small><h2>{camera.name}</h2></div></div><p className="coverage-camera-status"><i className={camera.status} />{statusNames[camera.status]}</p>
    <dl className="coverage-properties">{fields.map(([name, value, unit]) => <div key={name}><dt>{name}</dt><dd>{formatValue(value, unit)}</dd></div>)}</dl></>;
}
export default function CoveragePage() {
  const [source, setSource] = useState<'mock' | 'engine'>(import.meta.env.VITE_COVERAGE_DATA_URL ? 'engine' : 'mock'), [url, setUrl] = useState(import.meta.env.VITE_COVERAGE_DATA_URL || ''),
    [dataset, setDataset] = useState<CoverageDataset | null>(null), [loading, setLoading] = useState(true), [error, setError] = useState<string | null>(null),
    [reload, setReload] = useState(0), [scenarioId, setScenarioId] = useState('baseline'), [selection, setSelection] = useState<CoverageSelection>(null),
    [visible, setVisible] = useState(initialLayers), [panelOpen, setPanelOpen] = useState(true), [expanded, setExpanded] = useState(false),
    [focus, setFocus] = useState<{ id: string; nonce: number } | null>(null), [compare, setCompare] = useState(true), [layersOpen, setLayersOpen] = useState(true);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    setLoading(true); setError(null); setDataset(null); setSelection(null); setFocus(null); setScenarioId('baseline');
    const target = source === 'mock' ? '/coverage/engine/index.json' : url.trim();
    if (!target) { setLoading(false); setError('Укажите URL JSON-экспорта Coverage Engine или откройте локальный JSON-файл.'); return () => controller.abort(); }
    void fetchCoverage(target, controller.signal).then(data => {
      if (!controller.signal.aborted) setDataset(data);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Не удалось загрузить покрытие');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
    // URL is applied explicitly with the Load button, not on every keystroke.
  }, [source, reload]);
  useEffect(() => {
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setExpanded(false); };
    window.addEventListener('keydown', escape); return () => window.removeEventListener('keydown', escape);
  }, []);
  const snapshot = useMemo(() => dataset ? snapshotFor(dataset, scenarioId) : null, [dataset, scenarioId]);
  const scenario = dataset?.scenarios.find(item => item.id === scenarioId);
  const camera = snapshot?.cameras.find(item => selection?.kind === 'camera' && item.id === selection.id);
  const area = selection?.kind === 'area' ? snapshot?.layers[selection.layer]?.features.find(item => item.properties.id === selection.id) : null;
  const rows = useMemo(() => [...(snapshot?.cameras ?? [])].sort((a, b) => (b.potential_loss_m2 ?? -1) - (a.potential_loss_m2 ?? -1)), [snapshot]);
  function exportDataset() {
    if (!dataset) return;
    const href = URL.createObjectURL(new Blob([JSON.stringify(dataset)], {type:'application/json'}));
    const link = document.createElement('a'); link.href = href; link.download = 'citylens-coverage.json'; link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
  function selectCamera(id: string) { setSelection({ kind: 'camera', id }); setPanelOpen(true); setFocus(previous => ({ id, nonce: (previous?.nonce ?? 0) + 1 })); }
  function selectFeature(value: CoverageSelection) { setSelection(value); setPanelOpen(true); }
  function toggleLayer(id: LayerId) { setVisible(previous => { const next = new Set(previous); if (next.has(id)) next.delete(id); else next.add(id); return next; }); }
  const cameraScenario = (kind: 'camera_off' | 'glare') => dataset?.scenarios.find(item => item.kind === kind && item.camera_ids.length === 1 && item.camera_ids[0] === camera?.id);
  const metrics = snapshot?.metrics;
  const cards = [
    ['Общее покрытие', metrics?.coverage_pct ?? null, '%', ShieldCheck], ['Слепые зоны', metrics?.blind_area_m2 ?? null, 'м²', AlertTriangle],
    ['Резервируемое покрытие', metrics?.redundant_pct ?? null, '%', Layers], ['Неизвестное покрытие', metrics?.unknown_area_m2 ?? null, 'м²', MapPinned],
    ['Работающие камеры', metrics?.working_cameras ?? null, '', Video], ['Ухудшенная видимость', metrics?.degraded_cameras ?? null, '', AlertTriangle],
  ] as const;
  return <section className={'coverage-page' + (expanded ? ' is-expanded' : '')} aria-label="Карта покрытия инфраструктуры" aria-busy={loading}>
    <div className="coverage-source-bar">
      <div><span className="coverage-mode">{dataset?.synthetic || source === 'mock' ? 'MOCK' : 'ЭКСПОРТ'}</span><span>{dataset?.synthetic || source === 'mock' ? 'Вымышленный учебный район. Не покрытие Москвы.' : 'Данные внешнего экспорта Coverage Engine'}</span></div>
      <div className="coverage-source-actions"><button disabled={!dataset || loading} onClick={exportDataset}>Скачать JSON</button><button aria-pressed={source === 'mock'} onClick={() => setSource('mock')}>MOCK</button><button aria-pressed={source === 'engine'} onClick={() => setSource('engine')}>Coverage Engine</button></div>
    </div>
    {source === 'engine' && <form className="coverage-import" onSubmit={event => { event.preventDefault(); setReload(value => value + 1); }}>
      <input aria-label="URL экспорта Coverage Engine" placeholder="URL JSON-экспорта" value={url} onChange={event => setUrl(event.target.value)} /><button type="submit">Загрузить</button>
      <label className="coverage-file">Открыть JSON<input type="file" accept=".json,application/json" onChange={async event => {
        const file = event.target.files?.[0]; if (!file) return;
        request.current?.abort(); setLoading(false); setError(null);
        try { if (file.size > 10 * 1024 * 1024) throw new Error('Файл больше 10 МБ'); const data = parseCoverage(JSON.parse(await file.text())); setDataset(data); setScenarioId('baseline'); setSelection(null); setFocus(null); }
        catch (reason) { setDataset(null); setError(reason instanceof Error ? reason.message : 'Ошибка файла'); }
        event.target.value = '';
      }} /></label>
    </form>}
    <div className="coverage-summary">{cards.map(([name, value, unit, Icon]) => <article className="panel coverage-kpi" key={name}><div><Icon size={15} /><h2>{name}</h2></div><strong>{loading ? '…' : formatValue(value, unit)}</strong></article>)}</div>
    <div className="coverage-toolbar">
      <div><h2>Покрытие инфраструктуры</h2><p>{dataset?.name ?? 'Подготовка карты'}{dataset ? ' · ' + (dataset.generated_at ? new Date(dataset.generated_at).toLocaleString('ru-RU') : 'экспорт Coverage Engine') : ''}</p></div>
      <div className="coverage-tools"><button aria-expanded={layersOpen} onClick={() => setLayersOpen(value => !value)}><Layers size={15} />Слои</button><button aria-expanded={panelOpen} onClick={() => setPanelOpen(value => !value)}>{panelOpen ? <ChevronRight size={15} /> : <ChevronLeft size={15} />}{panelOpen ? 'Свернуть панель' : 'Показать панель'}</button><button aria-label={expanded ? 'Выйти из полноэкранной карты' : 'Развернуть карту'} onClick={() => setExpanded(value => !value)}>{expanded ? <Minimize size={16} /> : <Expand size={16} />}</button></div>
    </div>
    {error && <div className="coverage-state coverage-error" role="alert"><AlertTriangle size={20} /><p>{error}</p><button onClick={() => setReload(value => value + 1)}>Повторить</button><small>MOCK не подставляется при ошибке. Выбрать его можно вручную.</small></div>}
    {loading && <div className="coverage-state" role="status">Загрузка геометрии и аналитики покрытия…</div>}
    {!loading && dataset && snapshot && <>
      <div className={'coverage-layout' + (panelOpen ? '' : ' panel-closed')}>
        <div className="coverage-map-shell panel">
          <CoverageMap dataset={dataset} snapshot={snapshot} visible={visible} selection={selection} focus={focus} onSelect={selectFeature} comparison={compare} />
          {layersOpen && <fieldset className="coverage-layers"><legend>Слои карты</legend>{layerDefinitions.map(layer => <label key={layer.id}><input type="checkbox" checked={visible.has(layer.id)} onChange={() => toggleLayer(layer.id)} /><i style={{ backgroundColor: layer.color }} className={layer.id} /><span>{layer.name}</span>{layer.minzoom > 0 && <small title="Доступен при приближении">{layer.minzoom}+</small>}</label>)}</fieldset>}
          <div className="coverage-map-badge">{dataset.synthetic ? 'MOCK · ' : ''}{dataset.cameras.length} камер · без внешних тайлов</div>
          {!snapshot.cameras.length && !Object.values(snapshot.layers).some(collection => collection?.features.length) && <div className="coverage-map-empty">Источник не содержит камер и геометрии</div>}
        </div>
        {panelOpen && <aside className="panel coverage-context" aria-label="Контекст покрытия">
          <div className="coverage-section-label">{camera ? 'Выбранная камера' : area ? 'Выбранный участок' : 'Анализ территории'}</div>
          {camera ? <CameraDetails camera={camera} /> : area ? <><h2>{area.properties.name}</h2><p className="coverage-muted">{layerDefinitions.find(item => item.id === (selection?.kind === 'area' ? selection.layer : ''))?.name}</p><dl className="coverage-properties"><div><dt>ID участка</dt><dd>{area.properties.id}</dd></div><div><dt>Геометрия</dt><dd>{area.geometry.type}</dd></div></dl><p>Связанные камеры</p><div className="coverage-related">{area.properties.camera_ids?.map(id => <button key={id} onClick={() => selectCamera(id)}>{id}</button>) ?? 'Нет данных'}</div></> : <div className="coverage-context-intro"><MapPinned size={30} /><h2>Анализ покрытия района</h2><p>Выберите камеру или полигон на карте. Здесь появятся геометрия, характеристики и влияние отказа.</p><dl className="coverage-properties"><div><dt>Фактическая площадь</dt><dd>{formatValue(metrics?.covered_area_m2 ?? null, 'м²')}</dd></div><div><dt>Источник</dt><dd>{dataset.engine ? 'Rust Coverage Engine' : dataset.synthetic ? 'Синтетический fixture' : 'Coverage Engine'}</dd></div></dl></div>}
          <section className="coverage-simulation"><h3>Моделирование</h3><p className="coverage-muted">Только подготовленные сценарии источника.</p>
            <label>Сценарий<select aria-label="Сценарий покрытия" value={scenarioId} onChange={event => setScenarioId(event.target.value)}><option value="baseline">Исходное состояние</option>{dataset.scenarios.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            {camera && <div className="coverage-camera-actions"><button disabled={!cameraScenario('camera_off')} onClick={() => setScenarioId(cameraScenario('camera_off')!.id)}>Отключить тестовую камеру</button><button disabled={scenarioId === 'baseline'} onClick={() => setScenarioId('baseline')}>Включить / восстановить</button><button disabled={!cameraScenario('glare')} onClick={() => setScenarioId(cameraScenario('glare')!.id)}>Частичная засветка</button>{!cameraScenario('camera_off') && <small>Источник не предоставил сценарий отключения этой камеры.</small>}</div>}
            {scenario && <p className="coverage-scenario-note">{scenario.description}</p>}
            <button className="coverage-reset" disabled={scenarioId === 'baseline'} onClick={() => setScenarioId('baseline')}><RotateCcw size={14} />Восстановить исходное</button>
            <label className="coverage-compare-toggle"><input type="checkbox" checked={compare} onChange={event => setCompare(event.target.checked)} />Сравнить до и после</label>
            {compare && <div className="coverage-comparison" aria-live="polite"><div><span>Покрытие до</span><b>{formatValue(dataset.metrics.coverage_pct, '%')}</b></div><div><span>После</span><b>{formatValue(metrics?.coverage_pct ?? null, '%')}</b></div><div><span>Изменение площади</span><b>{formatValue(scenario ? scenario.comparison.covered_area_delta_m2 : 0, 'м²')}</b></div><div><span>Изменение покрытия</span><b>{formatValue(scenario ? scenario.comparison.coverage_delta_pp : 0, 'п.п.', 2)}</b></div></div>}
          </section>
        </aside>}
      </div>
      <div className="coverage-legend" aria-label="Легенда покрытия">{compare && scenario?.changes && <span><i className="static_blind" style={{borderStyle:"dashed",borderWidth:2}} />Потерянное подтверждённое покрытие · пунктир</span>}<span><i className="actual" />Подтверждённое</span><span><i className="overlap" />Несколько камер</span><span><i className="degraded" />Ухудшенное · пунктир</span><span><i className="static_blind" />Слепая зона</span><span><i className="dynamic_blind" />Динамическая · штриховка</span><span><i className="unknown" />Неизвестное · штриховка</span></div>
      <section className="panel coverage-table"><div className="coverage-table-heading"><div><h2>Критичность камер</h2><p>По потенциальной потере покрытия при отказе</p></div><span>{rows.length} камер</span></div><div className="coverage-table-scroll"><table><thead><tr><th>Камера</th><th>Состояние</th><th>Уникальная площадь</th><th>Потеря площади</th><th>Потеря, п.п.</th><th>Резервирование</th></tr></thead><tbody>{rows.map(item => <tr key={item.id} className={camera?.id === item.id ? 'selected' : ''} onClick={() => selectCamera(item.id)}><td><button onClick={event => { event.stopPropagation(); selectCamera(item.id); }}>{item.id} · {item.name}</button></td><td>{statusNames[item.status]}</td><td>{formatValue(item.unique_area_m2, 'м²')}</td><td>{formatValue(item.potential_loss_m2, 'м²')}</td><td>{formatValue(item.potential_loss_pp)}</td><td>{item.has_redundancy === null ? 'Нет данных' : item.has_redundancy ? 'Есть' : 'Нет'}</td></tr>)}</tbody></table></div>{!rows.length && <p className="coverage-state">Нет данных о камерах</p>}</section>
    </>}
    <p className="coverage-footnote">{dataset?.synthetic || source === 'mock' ? (dataset?.engine ? 'MOCK: район и камеры синтетические. Геометрия, показатели и сценарии вычислены Rust Coverage Engine; это не измерения.' : 'MOCK: импортированы синтетические данные источника.') : 'Геометрия, показатели и изменения сценариев отображаются из экспорта без пространственных вычислений в браузере.'}</p>
  </section>;
}
