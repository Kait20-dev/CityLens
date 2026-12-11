import { Activity, Eye, Gauge } from 'lucide-react';
import type { DashboardCamera } from './model';
import { ExampleReading } from './ExampleReading';
import { display } from './model';
const statuses: Record<string,string> = {healthy:'Наблюдение пригодно',degraded:'Ухудшенная видимость',blind:'Наблюдение невозможно',offline:'Нет связи',unknown:'Нет данных'};
const issueNames: Record<string,string> = {overexposure:'Засветка',low_light:'Недостаточная освещённость',blur:'Размытие',occlusion:'Перекрытия',frozen_frame:'Застывший кадр',signal_lost:'Потеря сигнала'};
function Value({value,example,unit='',digits=1}:{value:number|null|undefined;example:number;unit?:string;digits?:number}) {
  const format=(n:number)=>display(n,digits)+(unit?' '+unit:'');
  return <ExampleReading value={value == null ? null : format(value)} example={format(example)}/>;
}
export function CameraEvidence({camera}:{camera:DashboardCamera}) {
  const observation=camera.observation, performance=camera.performance;
  return <div className="camera-evidence">
    <section className="panel"><h2><Activity size={17}/> Пешеходный поток</h2><dl className="evidence-values">
      <div><dt>Интенсивность</dt><dd><Value example={12} value={camera.flow} unit="чел./мин"/></dd></div>
      <div><dt>Удельная интенсивность</dt><dd><Value example={4} value={camera.specificFlow} unit="чел./(мин·м)" digits={2}/></dd></div>
      <div><dt>Пересечения контрольных линий</dt><dd><Value example={41} value={camera.entries != null && camera.exits != null ? camera.entries + camera.exits : camera.crossings} digits={0}/></dd></div>
      <div><dt>Прямое / обратное</dt><dd>{camera.entries == null || camera.exits == null ? <ExampleReading example="24 / 17"/> : display(camera.entries)+' / '+display(camera.exits)}</dd></div>
      <div><dt>Фактическое время наблюдения</dt><dd><Value example={900} value={camera.observedSeconds} unit="с"/></dd></div>
      <div><dt>Качество интервала</dt><dd><ExampleReading value={{valid:"Достоверные данные",degraded:"Неполный интервал",unavailable:"Наблюдения отсутствуют"}[camera.dataQuality ?? ""]} example="Неполный интервал"/></dd></div>
    </dl><p className="evidence-note">Пересечения — события на линиях, а не количество уникальных людей. Поток рассчитан Backend по фактически наблюдавшемуся времени.</p></section>
    <section className="panel"><h2><Eye size={17}/> Качество наблюдения</h2><dl className="evidence-values">
      <div><dt>Пригодная доля изображения</dt><dd><Value example={94} value={observation?.coverage == null ? null : observation.coverage * 100} unit="%"/></dd></div>
      <div><dt>Статус</dt><dd><ExampleReading value={statuses[observation?.status ?? camera.visibilityStatus ?? "unknown"]} example="Наблюдение пригодно"/></dd></div>
      {['overexposure','low_light','blur','occlusion'].map(issue=><div key={issue}><dt>{issueNames[issue]}</dt><dd>{observation?.issues == null ? <ExampleReading example="Не отмечены"/> : observation.issues.includes(issue) ? 'Обнаружено' : 'Не отмечено'}</dd></div>)}
      <div><dt>Сдвиг камеры</dt><dd><ExampleReading example="0,3°"/></dd></div>
    </dl><p className="evidence-note">Причины: {observation?.issues == null ? <ExampleReading example="Не отмечены"/> : observation.issues.length ? observation.issues.map(issue=>issueNames[issue] ?? issue).join(', ') : 'Не отмечены'}. Доля пикселей не является физической площадью или точностью распознавания.</p></section>
    <section className="panel"><h2><Gauge size={17}/> Производительность</h2><dl className="evidence-values">
      <div><dt>FPS источника</dt><dd><Value example={25} value={performance?.sourceFps}/></dd></div>
      <div><dt>FPS инференса</dt><dd><Value example={10} value={performance?.inferenceFps ?? camera.fps}/></dd></div>
      <div><dt>Режим</dt><dd><ExampleReading value={performance?.mode?.toUpperCase()} example="NORMAL"/></dd></div>
      <div><dt>Execution Provider</dt><dd><ExampleReading value={performance?.provider} example="CUDA"/></dd></div>
      <div><dt>Задержка обработки</dt><dd><Value example={95} value={performance?.latencyMs} unit="мс"/></dd></div>
      <div><dt>Пропущенные кадры</dt><dd><Value example={0} value={performance?.droppedFrames} digits={0}/></dd></div>
    </dl><p className="evidence-note">Показатели без метки «Демо» взяты из последней телеметрии.</p></section>
  </div>;
}
