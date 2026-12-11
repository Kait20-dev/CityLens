import { useEffect, useRef, useState } from 'react';
export const MOSCOW_OFFSET_MS = 3 * 3600000;
export const moscowDate = (epoch: number) => new Date(epoch + MOSCOW_OFFSET_MS).toISOString().slice(0,10);
export function parseNetworkTime(value: unknown): number {
  const data = value as Record<string,unknown>;
  if (!data || typeof data !== 'object') throw new Error('Некорректное сетевое время');
  let stamp: string;
  if (data.timezone === 'Europe/Moscow' && typeof data.utc_datetime === 'string') stamp = data.utc_datetime;
  else if (data.timeZone === 'Europe/Moscow' && typeof data.dateTime === 'string') stamp = data.dateTime.slice(0,23) + '+03:00';
  else throw new Error('Источник не подтвердил московское время');
  const epoch = Date.parse(stamp); if (!Number.isFinite(epoch)) throw new Error('Некорректная дата источника');
  return epoch;
}
const sources = [
  'https://timeapi.io/api/Time/current/zone?timeZone=Europe%2FMoscow',
  'https://worldtime.timezone.io/api/timezone/Europe/Moscow',
];
export function useNetworkClock() {
  const [sample,setSample]=useState<{epoch:number;monotonic:number}|null>(null),[nowMs,setNowMs]=useState<number|null>(null),
    [status,setStatus]=useState('Синхронизация московского времени…'),[revision,setRevision]=useState(0);
  const anchor=useRef(sample);anchor.current=sample;
  useEffect(()=>{
    const controller=new AbortController();let pending=false;
    async function sync(){
      if(pending)return;pending=true;
      try {
        let last:unknown;
        for(const url of sources){
          try {
            const started=performance.now();
            const response=await fetch(url+(url.includes('?')?'&':'?')+'_sync='+crypto.randomUUID(),{credentials:'omit',cache:'no-store',signal:AbortSignal.any([controller.signal,AbortSignal.timeout(8000)])});
            if(!response.ok)throw new Error('HTTP '+response.status);
            const epoch=parseNetworkTime(await response.json()),received=performance.now();
            if(controller.signal.aborted)return;
            const next={epoch:epoch+(received-started)/2,monotonic:received};setSample(next);setNowMs(next.epoch);setStatus('МСК · время синхронизировано по сети');return;
          } catch(error){if(controller.signal.aborted)return;last=error;}
        }
        throw last;
      } catch {if(!controller.signal.aborted)setStatus(anchor.current?'МСК · нет связи, отсчёт от последней синхронизации':'Сетевое время недоступно. Часы устройства не используются.');}
      finally{pending=false;}
    }
    void sync();const refresh=setInterval(()=>void sync(),300000);
    const online=()=>void sync();window.addEventListener('online',online);window.addEventListener('focus',online);
    return()=>{controller.abort();clearInterval(refresh);window.removeEventListener('online',online);window.removeEventListener('focus',online);};
  },[revision]);
  useEffect(()=>{if(!sample)return;const tick=()=>setNowMs(sample.epoch+performance.now()-sample.monotonic);tick();const id=setInterval(tick,1000);return()=>clearInterval(id);},[sample]);
  return {nowMs,status,retry:()=>setRevision(x=>x+1)};
}
