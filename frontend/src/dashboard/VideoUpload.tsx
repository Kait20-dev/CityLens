import { useEffect, useRef, useState } from 'react';
import { Upload } from 'lucide-react';
import { getJob, STAGES, uploadPath, uploadVideo, type VideoJob } from './videos';

const POLL_MS = 2000;
const VIDEO_EXT = /\.(mp4|mov|m4v|mkv|webm|avi)$/i;

type Props = { onCompleted?: (videoId: string) => void };

// Upload -> server queue -> GPU processing; opens the result when the Backend reports completion.
export function VideoUpload({ onCompleted }: Props) {
  const endpoint = uploadPath();
  const input = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [share, setShare] = useState<number | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  async function follow(jobId: string, signal: AbortSignal) {
    for (;;) {
      const job: VideoJob = await getJob(jobId, signal);
      if (job.status === 'completed') { setMessage('Обработка завершена.'); setShare(1); onCompleted?.(job.id); return; }
      if (job.status === 'failed') throw new Error(job.error || 'Обработка завершилась ошибкой');
      const stage = STAGES[job.stage] ?? job.stage;
      setShare(job.status === 'processing' ? job.progress : null);
      setMessage(job.status === 'queued'
        ? `В очереди${job.queue?.reason ? `: ${job.queue.reason}` : ''}`
        : `${stage} · ${Math.round(job.progress * 100)}%`);
      await new Promise(resolve => setTimeout(resolve, POLL_MS));
      if (signal.aborted) return;
    }
  }

  async function upload(file: File) {
    if (!endpoint || controller.current) return;
    if (!file.size || !(file.type.startsWith('video/') || VIDEO_EXT.test(file.name))) {
      setMessage('Выберите непустой видеофайл (MP4, MOV, MKV, WebM, AVI).'); return;
    }
    const current = new AbortController(); controller.current = current;
    setBusy(true); setShare(0); setMessage('Загрузка видео…');
    try {
      const jobId = await uploadVideo(endpoint, file, value => { setShare(value); setMessage(`Загрузка видео · ${Math.round(value * 100)}%`); }, current.signal);
      setMessage('Видео принято, задача в очереди.'); setShare(null);
      await follow(jobId, current.signal);
    } catch (error) {
      if (!current.signal.aborted) { setMessage(error instanceof Error ? error.message : 'Ошибка загрузки видео.'); setShare(null); }
    } finally {
      if (!current.signal.aborted) setBusy(false);
      controller.current = null;
    }
  }

  const label = busy ? 'Видео обрабатывается' : 'Загрузить видео';
  return <div className="system-video-upload">
    <input ref={input} type="file" accept="video/*,.mkv" hidden onChange={event => {
      const file = event.currentTarget.files?.[0]; event.currentTarget.value = '';
      if (file) void upload(file);
    }} />
    <button type="button" className="video-upload-button" disabled={!endpoint || busy} aria-label={label} aria-busy={busy}
      title={endpoint ? 'Загрузить видео для обработки на GPU' : 'Backend API загрузки ещё не настроен'} onClick={() => input.current?.click()}>
      <Upload size={19} aria-hidden="true" />
    </button>
    {message && <div className="video-upload-status" role="status">
      <p className="player-note">{message}</p>
      {share !== null && <progress max={1} value={share} aria-label="Прогресс обработки" />}
    </div>}
  </div>;
}
