import type { Map as LibreMap } from 'maplibre-gl';
// GPU feature-state updates only: polygon geometry never travels to a worker per frame.
export function animateSectorLoads(map:LibreMap,current:Map<string,number|null>,target:Map<string,number|null>,duration:number){
  if([...target].every(([id,value])=>current.has(id)&&current.get(id)===value))return()=>{};
  let raf=0,cancelled=false,lastDraw=-Infinity;
  const start=performance.now(),from=new Map(current);
  function draw(now:number){
    if(cancelled)return;
    const progress=duration>0?Math.min(1,(now-start)/duration):1;
    if(now-lastDraw>=32||progress===1){
      const t=duration>=250?progress:progress*progress*(3-2*progress);
      for(const [id,end] of target){
        const initial=from.get(id),value=initial==null||end===null?end:initial+(end-initial)*t;
        if(current.has(id)&&current.get(id)===value)continue;
        current.set(id,value);map.setFeatureState({source:'sectors',id:Number(id)},{known:value!==null,value:value??0});
      }
      lastDraw=now;
    }
    if(progress<1)raf=requestAnimationFrame(draw);
  }
  draw(start);
  return()=>{cancelled=true;cancelAnimationFrame(raf);};
}
