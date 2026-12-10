import { Activity, Eye, Gauge } from 'lucide-react';
import type { DashboardCamera } from './model';
import { display } from './model';
const statuses: Record<string,string> = {healthy:'Наблюдение пригодно',degraded:'Ухудшенная видимость',blind:'Наблюдение невозможно',offline:'Нет связи',unknown:'Нет данных'};
const issueNames: Record<string,string> = {overexposure:'Засветка',low_light:'Недостаточная освещённость',blur:'Размытие',occlusion:'Перекрытия',frozen_frame:'Застывший кадр',signal_lost:'Потеря сигнала'};
function Value({value,unit='',digits=1}:{value:number|null|undefined;unit?:string;digits?:number}) { return <>{display(value,digits)}{value != null && unit ? ' '+unit : ''}</>; }
export function CameraEvidence({camera}:{camera:DashboardCamera}) {
  const observation=camera.observation, performance=camera.performance;
  return <div className="camera-evidence">
    <section className="panel"><h2><Activity size={17}/> Пешеходный поток</h2><dl className="evidence-values">
      <div><dt>Интенсивность</dt><dd><Value value={camera.flow} unit="чел./мин"/></dd></div>
      <div><dt>Удельная интенсивность</dt><dd><Value value={camera.specificFlow} unit="чел./(мин·м)" digits={2}/></dd></div>
      <div><dt>Пересечения контрольных линий</dt><dd><Value value={camera.crossings} digits={0}/></dd></div>
      <div><dt>Вход / выход</dt><dd>{camera.entries == null || camera.exits == null ? 'Нет данных' : display(camera.entries)+' / '+display(camera.exits)}</dd></div>
      <div><dt>Фактическое время наблюдения</dt><dd><Value value={camera.observedSeconds} unit="с"/></dd></div>
      <div><dt>Качество интервала</dt><dd>{{valid:'Достоверные данные',degraded:'Неполный интервал',unavailable:'Нет данных'}[camera.dataQuality ?? 'unavailable'] ?? 'Нет данных'}</dd></div>
    </dl><p className="evidence-note">Пересечения — события на линиях, а не количество уникальных людей. Поток рассчитан Backend по фактически наблюдавшемуся времени.</p></section>
    <section className="panel"><h2><Eye size={17}/> Качество наблюдения</h2><dl className="evidence-values">
      <div><dt>Пригодная доля изображения</dt><dd><Value value={observation?.coverage == null ? null : observation.coverage * 100} unit="%"/></dd></div>
      <div><dt>Статус</dt><dd>{statuses[observation?.status ?? camera.visibilityStatus ?? 'unknown'] ?? 'Нет данных'}</dd></div>
      {['overexposure','low_light','blur','occlusion'].map(issue=><div key={issue}><dt>{issueNames[issue]}</dt><dd>{observation?.issues == null ? 'Нет данных' : observation.issues.includes(issue) ? 'Обнаружено' : 'Не отмечено'}</dd></div>)}
      <div><dt>Сдвиг камеры</dt><dd title="Действующий Visibility API не предоставляет этот признак">Нет данных</dd></div>
    </dl><p className="evidence-note">Причины: {observation?.issues == null ? 'Нет данных' : observation.issues.length ? observation.issues.map(issue=>issueNames[issue] ?? issue).join(', ') : 'Не отмечены'}. Доля пикселей не является физической площадью или точностью распознавания.</p></section>
    <section className="panel"><h2><Gauge size={17}/> Производительность</h2><dl className="evidence-values">
      <div><dt>FPS источника</dt><dd><Value value={performance?.sourceFps}/></dd></div>
      <div><dt>FPS инференса</dt><dd><Value value={performance?.inferenceFps ?? camera.fps}/></dd></div>
      <div><dt>Режим</dt><dd>{performance?.mode?.toUpperCase() ?? 'Нет данных'}</dd></div>
      <div><dt>Execution Provider</dt><dd>{performance?.provider ?? 'Нет данных'}</dd></div>
      <div><dt>Задержка обработки</dt><dd><Value value={performance?.latencyMs} unit="мс"/></dd></div>
      <div><dt>Пропущенные кадры</dt><dd><Value value={performance?.droppedFrames} digits={0}/></dd></div>
    </dl><p className="evidence-note">Последняя телеметрия источника. Пропущенные значения не заменяются нулём.</p></section>
  </div>;
}
