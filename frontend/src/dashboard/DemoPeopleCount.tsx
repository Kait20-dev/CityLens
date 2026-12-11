import { useEffect, useState } from 'react';
import { display } from './model';

// Isolated state keeps the map from rendering on each demo counter tick.
export function DemoPeopleCount({ base, enabled }: { base: number | null; enabled: boolean }) {
  const [extra, setExtra] = useState(0);
  useEffect(() => {
    if (!enabled || base === null) return;
    let timer: ReturnType<typeof setTimeout>;
    let disposed = false;
    const schedule = () => {
      timer = setTimeout(() => {
        if (disposed) return;
        setExtra(value => value + 1);
        schedule();
      }, 100 + Math.floor(Math.random() * 1901));
    };
    schedule();
    return () => { disposed = true; clearTimeout(timer); };
  }, [enabled, base]);
  return <>{display(base === null ? null : base + (enabled ? extra : 0))}</>;
}
