import { useEffect, useRef, useState } from 'react';
import { Upload } from 'lucide-react';
import { apiUrl, ApiError } from './client';

// Proposed upload boundary; enabled only when the backend supplies its route.
export function VideoUpload() {
  const endpoint = (import.meta.env.VITE_VIDEO_UPLOAD_PATH || '').trim();
  const configured = /^\/api\//.test(endpoint) && !/[?#]/.test(endpoint);
  const input = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  useEffect(() => () => request.current?.abort(), []);
  async function upload(file: File) {
    if (!configured || request.current) return;
    if (!file.size || !file.type.startsWith('video/')) {
      setMessage('Выберите непустой видеофайл.'); return;
    }
    const controller = new AbortController(); request.current = controller;
    const timeout = setTimeout(() => controller.abort('timeout'), 120000);
    setBusy(true); setMessage('Загрузка видео…');
    const body = new FormData(); body.append('file', file, file.name);
    try {
      const response = await fetch(apiUrl(endpoint), { method: 'POST', body, credentials: 'same-origin', signal: controller.signal, headers: { Accept: 'application/json' } });
      if (!response.ok) throw new ApiError(response.status, endpoint);
      if (!controller.signal.aborted) setMessage('Видео принято сервером. Это не подтверждает завершение обработки.');
    } catch (error) {
      if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : 'Ошибка загрузки видео.');
      else if (controller.signal.reason === 'timeout') setMessage('Сервер не ответил за 2 минуты. Проверьте результат перед повторной загрузкой.');
    } finally {
      clearTimeout(timeout);
      if (!controller.signal.aborted || controller.signal.reason === 'timeout') setBusy(false);
      request.current = null;
    }
  }
  return <div className="system-video-upload">
    <input ref={input} type="file" accept="video/*" hidden onChange={event => {
      const file = event.currentTarget.files?.[0]; event.currentTarget.value = '';
      if (file) void upload(file);
    }} />
    <button type="button" className="video-upload-button" disabled={!configured || busy} aria-label={busy ? "Загрузка видео" : "Загрузить видео"} aria-busy={busy} title={configured ? 'Отправить видео в Backend' : 'Backend API загрузки ещё не настроен'} onClick={() => input.current?.click()}>
      <Upload size={19} aria-hidden="true" />
    </button>
    {message && <p className="player-note" role="status">{message}</p>}
  </div>;
}
