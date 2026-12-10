import type { DashboardCamera } from './model';
const materials = [
  {title:'Akihabara — Extreme Weather',id:import.meta.env.VITE_AKIHABARA_CAMERA_ID},
  {title:'Shibuya — Extreme Crowd',id:import.meta.env.VITE_SHIBUYA_CAMERA_ID},
];
export function ArchiveMaterials({cameras,onCamera}:{cameras:DashboardCamera[];onCamera:(id:string)=>void}) {
  return <details className="archive-materials"><summary>Материалы для защиты · Архивная аналитика</summary><div>{materials.map(material=>{
    const camera=cameras.find(camera=>camera.id===material.id), ready=!!camera?.media?.archive;
    return <article key={material.title}><b>{material.title}</b><span>{ready ? 'Архивная аналитика · MP4' : !material.id ? 'Камера записи ещё не назначена' : !camera ? 'Камера отсутствует в API' : 'Обработанная запись ещё не предоставлена'}</span><button disabled={!ready} onClick={()=>camera&&onCamera(camera.id)}>Открыть запись</button></article>;
  })}</div><p>Видео и результаты предоставляются разработчиками. Здесь не выполняется обработка или генерация показателей.</p></details>;
}
