import { useEffect, useRef } from "react";
import Hls from "hls.js";

export function ProcessedVideo({src, onError}: {src: string; onError: () => void}) {
  const ref = useRef<HTMLVideoElement>(null);
  const errorHandler = useRef(onError);
  errorHandler.current = onError;
  useEffect(() => {
    const video = ref.current;
    if (!video) return;
    if (src.endsWith(".m3u8") && !video.canPlayType("application/vnd.apple.mpegurl") && Hls.isSupported()) {
      const hls = new Hls({xhrSetup: xhr => { xhr.withCredentials = true; }});
      hls.loadSource(src);
      hls.attachMedia(video);
      hls.on(Hls.Events.ERROR, (_, data) => { if (data.fatal) errorHandler.current(); });
      return () => hls.destroy();
    }
    video.src = src;
  }, [src]);
  return <video ref={ref} controls onError={onError} />;
}
