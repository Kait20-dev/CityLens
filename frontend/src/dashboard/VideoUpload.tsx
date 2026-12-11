import { useEffect, useRef, useState } from 'react';
import { Upload } from 'lucide-react';
import { apiUrl, ApiError } from './client';

export type VideoJob = {
  id: string;
  name: string;
  status: 'queued' | 'processing' | 'completed' | 'failed';
  created_at: string;
  error: string | null;
  video: string | null;
  result: {
    density_per_m2?: number | null;
    occupancy_score?: number | null;
    people_in_zone: number | null;
    line_crossings: number | null;
    flow_per_min: number | null;
    visibility_percent: number | null;
  } | null;
};

export const VIDEO_API = '/api/v1/videos';
export const videoStatus = {
  queued: 'В очереди. Ожидает свободную GPU.',
  processing: 'Обработка на GPU',
  completed: 'Обработка завершена',
  failed: 'Ошибка обработки',
};

export function VideoUpload({ onQueued, job }: { onQueued: (id: string) => void; job: VideoJob | null }) {
  const input = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  useEffect(() => () => request.current?.abort(), []);

  async function upload(file: File) {
    if (request.current) return;
    if (!file.size || file.size > 128 * 1024 * 1024) {
      setMessage('Выберите непустой видеофайл размером до 128 МБ.');
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setMessage('Загрузка видео…');
    try {
      const endpoint = VIDEO_API + '?' + new URLSearchParams({ name: file.name });
      const response = await fetch(apiUrl(endpoint), {
        method: 'POST', body: file, credentials: 'same-origin',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(600_000)]),
        headers: { Accept: 'application/json', 'Content-Type': 'application/octet-stream' },
      });
      if (!response.ok) throw new ApiError(response.status, endpoint);
      const item: Pick<VideoJob, 'id'> = await response.json();
      onQueued(item.id);
      setMessage(videoStatus.queued);
    } catch (error) {
      if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : 'Ошибка загрузки видео.');
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      request.current = null;
    }
  }

  return <div className="system-video-upload">
    <input ref={input} type="file" accept="video/mp4,video/quicktime,.mov,.mp4" hidden onChange={event => {
      const file = event.currentTarget.files?.[0];
      event.currentTarget.value = '';
      if (file) void upload(file);
    }} />
    <button type="button" className="video-upload-button" disabled={busy} aria-label="Загрузить видео"
      aria-busy={busy} title="Загрузить видео для обработки" onClick={() => input.current?.click()}>
      <Upload size={19} aria-hidden="true" />
    </button>
    {(message || job) && <p className="player-note" role="status">{message === videoStatus.queued && job
      ? job.error ?? videoStatus[job.status] : message || job && videoStatus[job.status]}</p>}
  </div>;
}
