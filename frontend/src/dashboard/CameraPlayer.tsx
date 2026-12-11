import { localCameraMedia } from './localCameraMedia';
import { useEffect, useRef, useState } from 'react';
import { Expand, Eye, Layers, Video } from 'lucide-react';
import type { DashboardCamera } from './model';
import { ProcessedVideo } from './ProcessedVideo';
import { OperatorSession } from './OperatorSession';
import { mode } from './api';
import { overlayBox } from './media';

export function CameraPlayer({ camera }: { camera: DashboardCamera }) {
  const localMedia = localCameraMedia[camera.id];
  const host = useRef<HTMLDivElement>(null), previewHost = useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = useState({width: 0, height: 0}), [viewport, setViewport] = useState({width: 0, height: 0});
  useEffect(() => {
    const node = previewHost.current; if (!node) return;
    const resize = () => setViewport({width: node.clientWidth, height: node.clientHeight});
    const observer = new ResizeObserver(resize); observer.observe(node); resize();
    return () => observer.disconnect();
  }, []);
  const overlayStyle = overlayBox(dimensions, viewport);
  const [kind, setKind] = useState<'archive' | 'live'>(() => camera.media?.archive ? 'archive' : 'live');
  const [error, setError] = useState<string | null>(null), [previewFailed, setPreviewFailed] = useState(false), [revision, setRevision] = useState(0), [loggedOut, setLoggedOut] = useState(false);
  const [zone, setZone] = useState(false), [lines, setLines] = useState(false), [problems, setProblems] = useState(false);
  const src = camera.media ? camera.media[kind] : camera.streamUrl;
  const publicLive = kind === 'live' && !!src && new URL(src, location.origin).pathname.startsWith('/api/v1/live-media/');
  const preview = camera.media?.preview ?? camera.previewUrl;
  const processed = camera.media?.processed ?? true;
  const liveOverlays = kind === 'live' && !!src;
  const zoneAvailable = liveOverlays && !!camera.zone && camera.zone.points.length >= 3;
  const linesAvailable = liveOverlays && !!camera.lines?.some(line => line.points.length >= 2);
  const problemsAvailable = liveOverlays && !!camera.observation?.blindZones.length;
  useEffect(() => { setError(null); setPreviewFailed(false); }, [src, preview, revision]);
  useEffect(() => {
    const session = (event: Event) => {
      const logout = (event as CustomEvent<{action:string}>).detail?.action === 'logout';
      setLoggedOut(logout); setRevision(value => value + 1);
    };
    window.addEventListener('citylens-session', session); return () => window.removeEventListener('citylens-session', session);
  }, []);
  const reason = kind === 'archive' ? 'Координаты LIVE относятся к текущей конфигурации камеры.' : 'Источник не предоставил координаты этого слоя.';
  async function fullscreen() {
    try { if (document.fullscreenElement) await document.exitFullscreen(); else if (host.current?.requestFullscreen) await host.current.requestFullscreen(); else setError('Полноэкранный режим не поддерживается браузером.'); }
    catch { setError('Полноэкранный просмотр отклонён браузером.'); }
  }
  return <div className="video-panel camera-player" ref={host}>
    <div className="camera-preview" ref={previewHost}>
      {loggedOut && !publicLive ? <div className="signal-missing"><Video size={28}/><strong>Сессия завершена</strong><span>Войдите оператором, чтобы снова открыть медиа.</span></div>
      : src && !error ? <ProcessedVideo key={camera.id + kind + revision} src={src} autoPlay loop={!!localMedia} controls={!localMedia} onError={message => setError(message || 'Ошибка медиа')} onReady={(width,height)=>setDimensions({width,height})} />
      : preview && !previewFailed && !error ? <img src={preview} alt={'Превью ' + camera.name} onLoad={event=>setDimensions({width:event.currentTarget.naturalWidth,height:event.currentTarget.naturalHeight})} onError={() => setPreviewFailed(true)} />
      : <div className="signal-missing"><Video size={28}/><strong>{error ? 'Источник недоступен' : 'Медиа ещё не предоставлено'}</strong><span>{error || 'Backend не вернул MP4, HLS или превью для этой камеры.'}</span></div>}
      {(zone && zoneAvailable || lines && linesAvailable || problems && problemsAvailable) && <svg className="roi player-overlays" style={overlayStyle} viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="Аналитические слои источника">
        {zone && zoneAvailable && <polygon points={camera.zone!.points.map(p=>`${p.x*100},${p.y*100}`).join(' ')} fill="#ffffff14" stroke="#ffffff" strokeWidth=".3" />}
        {lines && linesAvailable && camera.lines?.map(line=><polyline key={line.id} points={line.points.map(p=>`${p.x*100},${p.y*100}`).join(' ')} fill="none" stroke="#e8c35c" strokeWidth=".4" />)}
        {problems && problemsAvailable && camera.observation?.blindZones.map((points,i)=><polygon key={i} points={points.map(p=>`${p.x*100},${p.y*100}`).join(' ')} fill="#ed686833" stroke="#ed6868" strokeWidth=".4" />)}
      </svg>}
      <div className="video-label"><b>{localMedia ? 'DEMO' : mode === 'demo' ? 'DEMO' : camera.media?.archive && kind === 'archive' ? 'АРХИВ' : publicLive ? 'LIVE' : src ? 'МЕДИА' : 'ПРЕВЬЮ'}</b></div>
      {!localMedia && <span className="preview-caption">{ camera.media?.archive && kind === 'archive' ? 'Архивная аналитика' : mode === 'demo' ? 'Демонстрационное изображение' : publicLive ? 'Прямая трансляция' : src ? 'Обработанный медиапоток' : 'Изображение источника'}</span>}
    </div>
    <div className="video-tools"><span>{camera.media?.archive && kind === 'archive' ? 'Архивная аналитика · MP4' : src ? 'Медиа источника' : 'Превью'}</span>
      {camera.media?.archive && camera.media?.live && <select aria-label="Формат медиа" value={kind} onChange={event=>setKind(event.target.value as 'archive'|'live')}><option value="archive">Архив MP4</option><option value="live">Поток HLS</option></select>}
      <button onClick={()=>setRevision(value=>value+1)} disabled={!src && !preview}>Повторить</button><button onClick={()=>void fullscreen()} aria-label="Полноэкранный просмотр"><Expand size={16}/></button>
    </div>
    <div className="player-layers" aria-label="Слои видео">
      <button disabled={processed || !src && !preview} title={processed ? 'Исходное изображение не публикуется Media API.' : 'Исходный источник'}><Eye size={13}/>Исходное</button>
      <button disabled={!processed || !src} aria-pressed={processed && !!src} title={!src ? 'Обработанное видео не предоставлено.' : 'Обработка уже встроена в видео.'}><Video size={13}/>Обработанное</button>
      <button disabled={!zoneAvailable} aria-pressed={zone} title={!zoneAvailable ? reason : 'Граница зоны из API'} onClick={()=>setZone(value=>!value)}>Зона</button>
      <button disabled={!linesAvailable} aria-pressed={lines} title={!linesAvailable ? reason : 'Контрольные линии из API'} onClick={()=>setLines(value=>!value)}>Линии</button>
      <button disabled={!problemsAvailable} aria-pressed={problems} title={!problemsAvailable ? reason : 'Проблемные области из API'} onClick={()=>setProblems(value=>!value)}>Видимость</button>
      <button disabled title="Media API не предоставляет метрическую сетку. Гомография из закрытых sidecar-файлов не передаётся браузеру."><Layers size={13}/>Метрическая сетка</button>
    </div>
    {liveOverlays && <p className="player-note">Зона и линии соответствуют текущей конфигурации камеры. Слой видимости показывает последнее наблюдение.</p>}
    {error && <p className="player-error" role="alert">{error}</p>}
    {src && <p className="player-note">Показатели API относятся к выбранному интервалу и не синхронизированы с позицией записи.</p>}
    <OperatorSession />
  </div>;
}
