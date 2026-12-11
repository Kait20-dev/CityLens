import { apiJSON, apiRequest, apiUrl, ApiError } from './client';

// Backend video archive API (/api/v1/videos). Values come only from the Backend:
// nothing here is generated, and a missing metric stays null (shown as N/A).
export type JobStatus = 'queued' | 'processing' | 'completed' | 'failed';
export type Point = [number, number];
export interface LayoutZone { id: string; name?: string; points: Point[]; method?: string }
export interface LayoutLine { id: string; name?: string; zone_id?: string | null; a: Point; b: Point; method?: string }
export interface Layout { zones: LayoutZone[]; lines: LayoutLine[] }
export interface Headline {
  zone_id?: string; people_mean: number | null; people_max: number | null; crossings: number | null;
  density_mean_per_m2: number | null; density_max_per_m2: number | null; occupancy_score: number | null;
}
export interface ZoneSummary extends Headline {
  name?: string; crossings_forward: number; crossings_backward: number; flow_per_min: number | null;
  flow_per_min_per_m: number | null; area_m2: number | null; length_m: number | null; width_m: number | null;
  geometry_quality?: string; observed_duration_sec: number;
}
export interface VideoSummary {
  zones: ZoneSummary[]; usable_area_m2: number | null; observed_duration_sec: number;
  visibility?: { healthy_share: number | null; label: string };
}
export interface VideoJob {
  id: string; origin?: string; status: JobStatus; stage: string; progress: number; title: string;
  created_at?: string; finished_at?: string | null; duration_sec: number | null; error?: string | null;
  media?: { video: string | null; preview: string | null } | null; headline?: Headline | null;
  observed_duration_sec?: number | null;
  queue?: { reason_code?: string; reason?: string; position?: number } | null;
  summary?: VideoSummary | null; layout?: Layout | null; editable_layout?: boolean;
  layout_source?: string | null; probe?: { width?: number; height?: number } | null;
}
export interface ZoneSeries { people: (number | null)[]; density_per_m2: (number | null)[]; flow_per_min_60s: (number | null)[]; occupancy_score_60s: (number | null)[] }
export interface VideoSeries { t: number[]; crossings_cumulative: number[]; zones: Record<string, ZoneSeries> }

const base = '/api/v1/videos';
const UPLOAD_ERRORS: Record<string, string> = {
  'File is not a readable video': 'Файл не является читаемым видео.',
  'Unreadable video': 'Файл не является читаемым видео.',
  'File has no video stream': 'В файле нет видеодорожки.',
  'Unsupported video resolution': 'Неподдерживаемое разрешение видео.',
  'Video duration is unknown': 'Не удалось определить длительность видео.',
  'Unsupported container: use MP4, MOV, MKV, WebM or AVI': 'Неподдерживаемый формат: используйте MP4, MOV, MKV, WebM или AVI.',
  'Video exceeds the upload size limit': 'Видео превышает допустимый размер загрузки.',
  'Not enough free disk space for this video': 'На сервере недостаточно места для этого видео.',
  'Video probing timed out': 'Проверка видео заняла слишком много времени.',
  'Upload interrupted': 'Загрузка прервана.',
  'Upload interrupted or malformed': 'Загрузка прервана или повреждена.',
  'Attach a non-empty video in the file field': 'Выберите непустой видеофайл.',
};
const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null;

export const uploadPath = (): string | null => {
  const endpoint = (import.meta.env.VITE_VIDEO_UPLOAD_PATH || '').trim();
  return /^\/api\//.test(endpoint) && !/[?#]/.test(endpoint) ? endpoint : null;
};

/** Multipart upload with byte progress (fetch has no upload progress). Resolves the job id. */
export function uploadVideo(path: string, file: File, onProgress: (share: number) => void, signal: AbortSignal): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', apiUrl(path));
    xhr.withCredentials = true;
    xhr.setRequestHeader('Accept', 'application/json');
    xhr.upload.onprogress = e => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onerror = () => reject(new Error('Сеть недоступна: загрузка прервана'));
    xhr.onabort = () => reject(new DOMException('aborted', 'AbortError'));
    xhr.onload = () => {
      let body: unknown = null;
      try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status !== 202) {
        const raw = isObject(body) && typeof body.message === 'string' ? body.message : '';
        const limit = /^Video must last from 1 s to (\d+) s$/.exec(raw);
        const detail = limit ? `Длительность видео должна быть от 1 до ${limit[1]} с.` : UPLOAD_ERRORS[raw] ?? raw;
        reject(detail && xhr.status !== 401 ? new Error(detail) : new ApiError(xhr.status, path)); return;
      }
      if (isObject(body) && typeof body.job_id === 'string') resolve(body.job_id);
      else reject(new Error('Backend не вернул job_id'));
    };
    signal.addEventListener('abort', () => xhr.abort(), { once: true });
    const form = new FormData(); form.append('file', file, file.name);
    xhr.send(form);
  });
}

const enc = (value: string) => encodeURIComponent(value);
export const getJob = async (job: string, signal?: AbortSignal) => await apiJSON(`${base}/jobs/${enc(job)}`, { signal }) as VideoJob;
export const getVideo = async (video: string, signal?: AbortSignal) => await apiJSON(`${base}/${enc(video)}`, { signal }) as VideoJob & { series?: VideoSeries | null };
export async function listVideos(signal?: AbortSignal): Promise<{ items: VideoJob[]; total: number }> {
  const body = await apiJSON(`${base}?limit=200`, { signal });
  if (!isObject(body) || !Array.isArray(body.items)) throw new Error('Некорректный ответ архива');
  return { items: body.items as VideoJob[], total: Number(body.total) || 0 };
}
export async function saveLayout(video: string, layout: Layout): Promise<void> {
  await apiRequest(`${base}/${enc(video)}/layout`, { method: 'PUT', body: JSON.stringify(layout), headers: { 'Content-Type': 'application/json' } });
}

export const STAGES: Record<string, string> = {
  uploaded: 'Загружено', queued: 'В очереди', queued_reanalysis: 'В очереди на пересчёт', download: 'Получение видео',
  normalize: 'Подготовка видео', inference: 'Детекция и трекинг (GPU)', layout: 'Поиск пешеходных зон',
  calibration: 'Метрическая калибровка', render: 'Рендер обработанного видео', upload: 'Сохранение результата',
  completed: 'Готово', failed: 'Ошибка', imported: 'Импортировано',
};
export const STATUS: Record<JobStatus, string> = { queued: 'В очереди', processing: 'Обработка', completed: 'Готово', failed: 'Ошибка' };
export const fmt = (v: number | null | undefined, digits = 1, unit = '') =>
  v === null || v === undefined || !Number.isFinite(v) ? 'N/A' : `${v.toLocaleString('ru-RU', { maximumFractionDigits: digits })}${unit}`;
export const clock = (s: number | null | undefined) => {
  if (s === null || s === undefined || !Number.isFinite(s)) return 'N/A';
  const m = Math.floor(s / 60); const sec = Math.floor(s % 60);
  return `${m}:${String(sec).padStart(2, '0')}`;
};
