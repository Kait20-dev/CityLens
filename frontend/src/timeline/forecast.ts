import { dayWindows, type LoadValues, type TimelineFrame } from './model';
const metrics = ['density','flow','congestion'] as const;
// Baseline estimate, not an engine measurement: a least-squares trend damped
// towards a plateau. Never infer a missing latest reading or fill past gaps.
function estimate(history: (LoadValues | undefined)[], horizon: number): LoadValues {
  const result: LoadValues = {density:null,flow:null,congestion:null};
  for(const metric of metrics){
    const latest=history.at(-1)?.[metric];if(latest==null)continue;
    const points=history.flatMap((reading,x)=>reading?.[metric]==null?[]:[{x,y:reading[metric]!}]);
    if(points.length<3)continue;
    const mx=points.reduce((s,p)=>s+p.x,0)/points.length,my=points.reduce((s,p)=>s+p.y,0)/points.length;
    const variance=points.reduce((s,p)=>s+(p.x-mx)**2,0);
    const slope=variance?points.reduce((s,p)=>s+(p.x-mx)*(p.y-my),0)/variance:0;
    const value=Math.max(0,latest+slope*horizon/(1+horizon/3));
    result[metric]=Number((metric==='congestion'?Math.min(10,value):value).toFixed(2));
  }
  return result;
}
export function forecastFrames(observed:TimelineFrame[],date:string,stepMinutes:number,nowMs:number):TimelineFrame[]{
  const last=observed.at(-1),step=stepMinutes*60000;
  if(!last||last.failed||last.forecast||nowMs<Date.parse(last.end)||nowMs-Date.parse(last.end)>=step)return [];
  const history=observed.slice(-6);if(history.length<3)return [];
  const future=dayWindows(date,stepMinutes).filter(window=>Date.parse(window.start)>=Date.parse(last.end));
  const forecast=future.map((window,i)=>{
    const project=(field:'sectors'|'cameras')=>Object.fromEntries(Object.keys(last[field]).map(id=>[id,estimate(history.map(frame=>frame.failed?undefined:frame[field][id]),i+1)]));
    return {...window,forecast:true,sectors:project('sectors'),cameras:project('cameras')};
  });
  return forecast.some(frame=>Object.values(frame.sectors).some(values=>metrics.some(metric=>values[metric]!==null)))?forecast:[];
}
