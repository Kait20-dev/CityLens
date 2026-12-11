import { useEffect, useState } from 'react';
import type { DashboardCamera } from './model';
import { normalizeCameraId, publicCamera, searchCameraIds } from './cameraCatalog';
export function CameraIdSearch({current,cameras,onSelect}:{current?:DashboardCamera;cameras:DashboardCamera[];onSelect:(camera:DashboardCamera)=>void}){
 const [catalog,setCatalog]=useState<DashboardCamera[]>([]),[query,setQuery]=useState(current?.id??''),[open,setOpen]=useState(false),[status,setStatus]=useState('Загрузка каталога ЦОДД…');
 useEffect(()=>{setQuery(current?.id??'');setOpen(false);},[current?.id]);
 useEffect(()=>{const controller=new AbortController();void fetch('/data/codd-cameras.geojson',{signal:controller.signal}).then(async response=>{if(!response.ok)throw new Error();return response.json();}).then((data:{features:{properties:{id:number};geometry:{coordinates:[number,number]}}[]})=>{if(!Array.isArray(data.features))throw new Error();setCatalog(data.features.map(f=>publicCamera(f.properties.id,...f.geometry.coordinates)));setStatus('');}).catch(()=>{if(!controller.signal.aborted)setStatus('Каталог ЦОДД не загружен. Доступны ID камер Backend.');});return()=>controller.abort();},[]);
 const all=[...cameras,...catalog.filter(c=>!cameras.some(item=>item.id===c.id))],matches=searchCameraIds(all,query);
 function choose(camera:DashboardCamera){onSelect(camera);setQuery(camera.id);setOpen(false);}
 return <div className="camera-id-search"><form role="search" aria-label="Поиск камеры по ID" onSubmit={event=>{event.preventDefault();const key=normalizeCameraId(query);const exact=all.find(c=>normalizeCameraId(c.id)===key||normalizeCameraId(c.id)==='CODD-'+key);if(exact)choose(exact);else if(matches.length===1)choose(matches[0]);else setOpen(true);}}>
  <label className="camera-id-label" htmlFor="camera-id">ID камеры</label><div><input id="camera-id" type="search" aria-label="ID камеры" autoComplete="off" placeholder="CODD-6969 или K-01" value={query} onChange={event=>{setQuery(event.target.value);setOpen(true);}}/><button type="submit">Найти</button></div>
 </form>{open&&<div className="camera-id-results" aria-label="Результаты поиска камер">{matches.slice(0,10).map(camera=><button type="button" key={camera.id} onClick={()=>choose(camera)}><b>{camera.id}</b><small>{camera.name}</small></button>)}{!matches.length&&<p role="status">Камера с таким ID не найдена{status?' · '+status:''}</p>}{matches.length>10&&<p>Найдено {matches.length}. Уточните ID.</p>}</div>}{status&&<small role="status">{status}</small>}</div>;
}
