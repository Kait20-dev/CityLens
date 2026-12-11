import { moscowInput } from "../moscowTime";
import { useEffect, useRef, useState } from 'react';
import { apiJSON, apiUrl } from './client';
import { OperatorSession } from './OperatorSession';
const object=(value:unknown):Record<string,unknown>=>value&&typeof value==='object'&&!Array.isArray(value)?value as Record<string,unknown>:{};
function delay(signal:AbortSignal) { return new Promise<void>((resolve,reject)=>{
  const abort=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'));};
  const timer=setTimeout(()=>{signal.removeEventListener('abort',abort);resolve();},1000);
  if(signal.aborted)abort();else signal.addEventListener('abort',abort,{once:true});
}); }
export function ReportsPanel({ initialEnd }: { initialEnd?: string }) {
  const endTime = initialEnd && Number.isFinite(Date.parse(initialEnd)) ? Date.parse(initialEnd) : Date.now();
  const [start,setStart]=useState(moscowInput(endTime-3600000)),[end,setEnd]=useState(moscowInput(endTime)),
    [status,setStatus]=useState('Сформируйте отчёт по данным Backend. Для защищённого режима войдите оператором.'),[document,setDocument]=useState<unknown>(null),[id,setId]=useState(''),[busy,setBusy]=useState(false);
  const running=useRef<AbortController|null>(null);
  useEffect(()=>{
    const session = (event: Event) => {
      if ((event as CustomEvent).detail?.action !== 'logout') return;
      running.current?.abort(); setBusy(false); setDocument(null); setId(''); setStatus('Сессия завершена.');
    };
    window.addEventListener('citylens-session',session);
    return ()=>{running.current?.abort(); window.removeEventListener('citylens-session',session);};
  },[]);
  async function generate(){
    if(busy)return;
    const from=Date.parse(start+':00+03:00'),to=Date.parse(end+':00+03:00');
    if(!Number.isFinite(from)||!Number.isFinite(to)||to<=from){setStatus('Выберите корректный интервал: конец позже начала.');return;}
    running.current?.abort();const controller=new AbortController();running.current=controller;
    setBusy(true);setStatus('Расчёт отчёта…');setDocument(null);setId('');
    try{
      const job=object(await apiJSON('/api/v1/reports',{method:'POST',signal:controller.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({interval_start:new Date(from).toISOString(),interval_end:new Date(to).toISOString()})}));
      if(typeof job.id!=='string')throw new Error('Backend вернул некорректный ID отчёта');
      const jobId=job.id;
      for(let attempt=0;attempt<100;attempt++){
        const result=object(await apiJSON('/api/v1/reports/'+encodeURIComponent(jobId),{signal:controller.signal}));
        if(result.status==='failed')throw new Error('Генерация завершилась ошибкой Backend');
        if(result.status==='completed'){
          if(result.document==null)throw new Error('Backend не вернул документ');
          setId(jobId);setDocument(result.document);
          const generation=object(object(result.document).generation);
          setStatus(typeof generation.fallback_reason==='string'?'Готов детерминированный отчёт: '+generation.fallback_reason:'Отчёт готов');return;
        }
        setStatus('Генерация отчёта…');await delay(controller.signal);
      }
      throw new Error('Превышено время ожидания. Повторите запрос позже.');
    }catch(error){if(!controller.signal.aborted)setStatus(error instanceof Error?error.message:'Ошибка Backend');}
    finally{if(!controller.signal.aborted)setBusy(false);}
  }
  return <section className="reports-panel"><h2>Аналитический отчёт Backend</h2><OperatorSession/>
    <div className="report-controls"><label>Начало МСК<input aria-label="Начало отчёта МСК" type="datetime-local" value={start} onChange={event=>setStart(event.target.value)} disabled={busy}/></label><label>Конец МСК<input aria-label="Конец отчёта МСК" type="datetime-local" value={end} onChange={event=>setEnd(event.target.value)} disabled={busy}/></label><button disabled={busy} onClick={()=>void generate()}>Сформировать отчёт</button></div>
    <p className="report-status" role="status">{status}</p>
    {id&&<div className="report-exports">{['json','csv','markdown','html'].map(format=><a key={format} href={apiUrl('/api/v1/reports/'+encodeURIComponent(id)+'/export/'+format)} download>{format.toUpperCase()}</a>)}</div>}
    {document!==null&&<details className="report-document"><summary>Документ отчёта</summary><pre>{JSON.stringify(document,null,2)}</pre></details>}
  </section>;
}
