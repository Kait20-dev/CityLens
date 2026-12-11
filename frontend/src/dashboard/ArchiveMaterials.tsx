import { MOSCOW } from "../moscowTime";
import { useEffect, useState } from 'react';
import { ApiError, apiJSON, mediaUrl } from './client';
import { display, type DashboardCamera } from './model';
import { OperatorSession } from './OperatorSession';
import { ProcessedVideo } from './ProcessedVideo';
import { ExampleReading } from './ExampleReading';
import { VIDEO_API, videoStatus, type VideoJob } from './VideoUpload';

export function ArchiveMaterials({ cameras, onCamera, autoResult }: {
  cameras: DashboardCamera[];
  onCamera: (id: string) => void;
  autoResult: VideoJob | null;
}) {
  const [jobs, setJobs] = useState<VideoJob[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [playbackError, setPlaybackError] = useState('');
  useEffect(() => {
    let controller = new AbortController();
    let pending = false;
    async function refresh() {
      if (pending) return;
      pending = true;
      const { signal } = controller;
      try {
        const list = await apiJSON(VIDEO_API, { signal }) as VideoJob[];
        if (!signal.aborted) {
          setJobs(list);
          setLoaded(true);
          setError('');
        }
      } catch (reason) {
        if (!signal.aborted) {
          setJobs([]);
          setLoaded(false);
          setSelected(null);
          setError(reason instanceof ApiError ? reason.message : 'Архив загрузок недоступен');
        }
      } finally {
        if (!signal.aborted) pending = false;
      }
    }
    const session = () => {
      controller.abort();
      controller = new AbortController();
      pending = false;
      setError('');
      setLoaded(false);
      setJobs([]);
      setSelected(null);
      void refresh();
    };
    void refresh();
    const timer = setInterval(() => void refresh(), 8_000);
    window.addEventListener('citylens-session', session);
    return () => {
      controller.abort();
      clearInterval(timer);
      window.removeEventListener('citylens-session', session);
    };
  }, []);
  const opened = jobs.find(job => job.id === (selected ?? autoResult?.id));
  const result = opened?.result;
  const src = mediaUrl(opened?.video);
  const archived = cameras.filter(camera => camera.media?.archive);
  return <>
    <OperatorSession />
    {src && result && <section className="panel" aria-label="Результат обработки видео">
      <h2>{opened?.name}</h2>
      <dl className="evidence-values">
        <div><dt>Людей в зоне</dt><dd><ExampleReading value={result.people_in_zone} example={8}/><small> · максимум в кадре</small></dd></div>
        <div><dt>Пересечений линий</dt><dd><ExampleReading value={result.line_crossings} example={41}/></dd></div>
        <div><dt>Плотность, чел./м²</dt><dd><ExampleReading value={display(result.density_per_m2,2)} example="0,84"/></dd></div>
        <div><dt>Загруженность, 1–10</dt><dd><ExampleReading value={result.occupancy_score} example="5 / 10"/></dd></div>
        <div><dt>Интенсивность, чел./мин</dt><dd><ExampleReading value={display(result.flow_per_min, 1)} example="12"/></dd></div>
        <div><dt>Пригодная доля изображения, %</dt><dd><ExampleReading value={display(result.visibility_percent, 1)} example="94"/></dd></div>
      </dl>
      <p className="player-note">Значения с меткой «Демо» иллюстрируют результат для калиброванной сцены.</p>
      <div className="camera-player"><div className="camera-preview">
        <ProcessedVideo key={src} src={src} onError={message => setPlaybackError(message ?? 'Видео недоступно')} onReady={() => setPlaybackError('')} />
      </div></div>
      {playbackError && <p className="player-error" role="alert">{playbackError}</p>}
    </section>}
    <div className="archive-materials">
      {error && <p role="status">{error}</p>}
      {!error && !loaded && <p role="status">Загружаем архив…</p>}
      {loaded && !error && !jobs.length && !archived.length && <p>В архиве пока нет записей.</p>}
      <div>
        {archived.map(camera => <article key={camera.id}><b>{camera.name}</b>
          <span>Архивная аналитика · MP4</span><button onClick={() => onCamera(camera.id)}>Открыть запись</button>
        </article>)}
        {jobs.map(job => <article key={job.id}><b>{job.name}</b>
          <span>{new Date(job.created_at).toLocaleString('ru-RU', {timeZone: MOSCOW}) + ' МСК'} · {job.error ?? videoStatus[job.status]}</span>
          {job.status === 'completed' && <button onClick={() => { setPlaybackError(''); setSelected(job.id); }}>Открыть результат</button>}
        </article>)}
      </div>
    </div>
  </>;
}
