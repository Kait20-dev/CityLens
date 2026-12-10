import { useEffect, useState } from 'react';
import type { Camera } from '../types';
function CameraPreview({camera}:{camera:Camera}) {
 const [failed,setFailed]=useState(false);
 useEffect(()=>setFailed(false),[camera.id]);
 return <div className="preview">{camera.previewUrl&&!failed?<img src={camera.previewUrl} alt={camera.name} onError={()=>setFailed(true)}/>:<span>Нет сигнала</span>}<small>cam-{camera.id}</small></div>;
}
export function CameraSidebar({camera,onClose}:{camera:Camera;onClose:()=>void}) {
 const [view,setView]=useState(false);
 useEffect(()=>{setView(false);},[camera.id]);
 useEffect(()=>{function key(e:KeyboardEvent){if(e.key==='Escape'){if(view)setView(false);else onClose();}}window.addEventListener('keydown',key);return ()=>window.removeEventListener('keydown',key);},[view,onClose]);
 return <aside className="sidebar" aria-label={camera.name}>
 <button className="close" aria-label="Закрыть панель" onClick={onClose}>×</button>
 <h1>{camera.name}</h1><p className="address">Адрес: {camera.address}</p>
 <CameraPreview camera={camera}/>
 <section className="score" aria-label="Демонстрационная оценка"><strong>баллов</strong><div>{camera.score}</div><svg viewBox="0 0 280 65" role="img" aria-label="История демонстрационной оценки"><polyline points={camera.history.map((v,i)=>[10+i*43,60-v*6].join(',')).join(' ')} fill="none" stroke="white" strokeWidth="3"/></svg></section>
 <p className="demo">{camera.description}</p>
 <button className="view-button" onClick={()=>setView(true)}>Просмотр</button>
 {view&&<div className="modal-backdrop" onClick={()=>setView(false)}><section role="dialog" aria-modal="true" aria-label={'Просмотр: '+camera.name} className="viewer" onClick={e=>e.stopPropagation()}><button autoFocus className="close" aria-label="Закрыть просмотр" onClick={()=>setView(false)}>×</button><h2>{camera.name}</h2>{camera.streamUrl?<video controls autoPlay src={camera.streamUrl} onError={e=>{e.currentTarget.hidden=true;}}/>:null}<p>{camera.streamUrl?'Источник: '+camera.streamUrl:'Трансляция не подключена'}</p><p>Демонстрационный режим</p></section></div>}
 </aside>;
}

