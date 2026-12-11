import { useEffect, useRef } from 'react';
import Hls from 'hls.js';
import { isHls } from './media';

// Same component boundary as feat/integration. All HLS code is bundled locally.
export function ProcessedVideo({ src, onError, onReady, loop = false, controls = true }: { src: string; loop?: boolean; controls?: boolean; onError: (message?: string) => void; onReady?: (width: number, height: number) => void }) {
  const ref = useRef<HTMLVideoElement>(null), handler = useRef(onError), ready = useRef(onReady);
  handler.current = onError; ready.current = onReady;
  useEffect(() => {
    const video = ref.current;
    if (!video) return;
    let hls: Hls | undefined, disposed = false;
    const fail = (message?: string) => { if (!disposed) handler.current(message); };
    if (isHls(src) && !video.canPlayType('application/vnd.apple.mpegurl')) {
      if (!Hls.isSupported()) fail('HLS недоступен в этом браузере. Выберите MP4, если он предоставлен.');
      else {
        hls = new Hls({ xhrSetup: xhr => { xhr.withCredentials = true; }, enableWorker: true });
        hls.on(Hls.Events.ERROR, (_, data) => {
          if (data.fatal) fail(data.response?.code === 401 || data.response?.code === 403 ? 'Для медиа требуется действующая сессия оператора.' : 'Ошибка загрузки HLS. Проверьте сессию, плейлист и сегменты.');
        });
        hls.attachMedia(video); hls.loadSource(src);
      }
    } else video.src = src;
    return () => {
      disposed = true; hls?.destroy(); video.pause(); video.removeAttribute('src'); video.load();
    };
  }, [src]);
  return <video ref={ref} loop={loop} autoPlay={loop} muted={loop} controls={controls} playsInline preload="metadata" crossOrigin="use-credentials" onLoadedMetadata={event => ready.current?.(event.currentTarget.videoWidth, event.currentTarget.videoHeight)} onError={() => handler.current('Медиа не воспроизводится. Проверьте авторизацию, наличие файла и поддержку кодека.')} aria-label="Видеозапись камеры" />;
}
