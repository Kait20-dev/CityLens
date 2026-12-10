import { useEffect, useRef, useState } from 'react';
import { Marker, NavigationControl } from 'maplibre-gl';
import { createMap } from '../map';
import { cameras } from '../data/cameras';
export function MapView({selected,onSelect}:{selected:string|null;onSelect:(id:string)=>void}) {
 const container=useRef<HTMLDivElement>(null);
 const markers=useRef<{id:string;element:HTMLButtonElement}[]>([]);
 const onSelectRef=useRef(onSelect); onSelectRef.current=onSelect;
 const [error,setError]=useState(false);
 const [retry,setRetry]=useState(0);
 useEffect(()=>{
  if(!container.current)return;
  let map:ReturnType<typeof createMap>;
  try {map=createMap(container.current);}catch {setError(true);return;}
  map.addControl(new NavigationControl({showCompass:false}),'bottom-left');
  map.on('error',()=>setError(true));
  map.on('idle',()=>{if(map.areTilesLoaded())setError(false);});
  markers.current=cameras.map(camera=>{
   const element=document.createElement('button');element.type='button';element.className='camera-marker '+camera.status;
   const icon=document.createElement('img');icon.src='/assets/marker-'+({healthy:'green',degraded:'yellow',offline:'red'}[camera.status])+'.svg';icon.alt='';element.append(icon);
   element.setAttribute('aria-label',camera.name);element.title=camera.name;
   element.onclick=()=>onSelectRef.current(camera.id);
   new Marker({element}).setLngLat([camera.longitude,camera.latitude]).addTo(map);
   return {id:camera.id,element};
  });
  const observer=new ResizeObserver(()=>map.resize());observer.observe(container.current);
  return ()=>{observer.disconnect();map.remove();markers.current=[];};
 },[retry]);
 useEffect(()=>{markers.current.forEach(m=>{m.element.classList.toggle('selected',m.id===selected);m.element.setAttribute('aria-pressed',String(m.id===selected));});},[selected,retry]);
 return <><div ref={container} className="map" aria-label="Карта демонстрационных камер Москвы"/>{error&&<div className="map-error" role="alert">Карта недоступна. Проверьте сеть и VITE_MAP_STYLE_URL. <button onClick={()=>{setError(false);setRetry(v=>v+1);}}>Повторить</button></div>}</>;
}

