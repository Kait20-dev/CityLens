import type { LoadValues, TimelineFrame } from './model';
export function interpolateNumber(a:number|null|undefined,b:number|null|undefined,t:number):number|null {
  if(t<=0)return a??null;if(t>=1)return b??null;
  return a==null||b==null?null:a+(b-a)*t;
}
export function interpolateFrame(frames:TimelineFrame[],position:number):TimelineFrame|null {
  if(!frames.length||!Number.isFinite(position)||position<0||position>frames.length-1)return null;
  const lo=Math.floor(position),hi=Math.ceil(position),t=position-lo,a=frames[lo],b=frames[hi];
  if(lo===hi)return a;
  const project=(field:'sectors'|'cameras')=>Object.fromEntries([...new Set([...Object.keys(a[field]),...Object.keys(b[field])])].map(id=>{
    const value:LoadValues={density:null,flow:null,congestion:null};
    for(const metric of ['density','flow','congestion'] as const)value[metric]=interpolateNumber(a.failed?null:a[field][id]?.[metric],b.failed?null:b[field][id]?.[metric],t);
    return [id,value];
  }));
  return {...(t<.5?a:b),forecast:!!(a.forecast||b.forecast),interpolated:true,sectors:project('sectors'),cameras:project('cameras')};
}
