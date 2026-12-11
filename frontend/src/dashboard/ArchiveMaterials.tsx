import { useEffect, useState } from 'react';
import { ApiError, apiJSON, mediaUrl } from './client';
import { display, type DashboardCamera } from './model';
import { OperatorSession } from './OperatorSession';
import { ProcessedVideo } from './ProcessedVideo';
import { VIDEO_API, videoStatus, type VideoJob } from './VideoUpload';

export function ArchiveMaterials({ cameras, onCamera, autoResult }: {
  cameras: DashboardCamera[];
  onCamera: (id: string) => void;
  autoResult: VideoJob | null;
}) {
  const [jobs, setJobs] = useState<VideoJob[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [playbackError, setPlaybackError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    async function refresh() {
      try {
        const list = await apiJSON(VIDEO_API, { signal: controller.signal }) as VideoJob[];
        if (!controller.signal.aborted) {
          setJobs(list);
          setError('');
        }
      } catch (reason) {
        if (!controller.signal.aborted) {
          setJobs([]);
          setSelected(null);
          setError(reason instanceof ApiError ? reason.message : 'Архив загрузок недоступен');
        }
      }
    }
    const session = () => {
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
        <div><dt>Людей в зоне</dt><dd>{display(result.people_in_zone)}<small> · максимум в кадре</small></dd></div>
        <div><dt>Пересечений линий</dt><dd>{display(result.line_crossings)}</dd></div>
        <div><dt>Плотность</dt><dd>Нет данных</dd></div>
        <div><dt>Загруженность, 1–10</dt><dd>Нет данных</dd></div>
        {result.flow_per_min != null && <div><dt>Интенсивность</dt><dd>{display(result.flow_per_min, 1)} чел./мин</dd></div>}
        {result.visibility_percent != null && <div><dt>Пригодная доля изображения</dt><dd>{display(result.visibility_percent, 1)} %</dd></div>}
      </dl>
      <p className="player-note">Зона охватывает весь кадр. Контрольная линия проходит по его горизонтальному центру. Для плотности и оценки загруженности нужна калибровка сцены.</p>
      <div className="camera-player"><div className="camera-preview">
        <ProcessedVideo key={src} src={src} onError={message => setPlaybackError(message ?? 'Видео недоступно')} onReady={() => setPlaybackError('')} />
      </div></div>
      {playbackError && <p className="player-error" role="alert">{playbackError}</p>}
    </section>}
    <div className="archive-materials">
      {error && <p role="status">{error}</p>}
      {!error && !jobs.length && !archived.length && <p>В архиве пока нет записей.</p>}
      <div>
        {archived.map(camera => <article key={camera.id}><b>{camera.name}</b>
          <span>Архивная аналитика · MP4</span><button onClick={() => onCamera(camera.id)}>Открыть запись</button>
        </article>)}
        {jobs.map(job => <article key={job.id}><b>{job.name}</b>
          <span>{new Date(job.created_at).toLocaleString('ru-RU')} · {job.error ?? videoStatus[job.status]}</span>
          {job.status === 'completed' && <button onClick={() => { setPlaybackError(''); setSelected(job.id); }}>Открыть результат</button>}
        </article>)}
      </div>
    </div>
  </>;
}
