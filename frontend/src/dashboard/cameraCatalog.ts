import { localCameraMedia } from './localCameraMedia';
import type { DashboardCamera } from './model';
export const normalizeCameraId = (id:string) => id.trim().toUpperCase().replace(/^К(?=-?\d)/,'K');
export function publicCamera(id:number,longitude:number,latitude:number):DashboardCamera {
  const metrics = localCameraMedia['CODD-'+id]?.metrics;
  return {id:'CODD-'+id,name:'Камера ЦОДД CODD-'+id,address:'Публичная камера ЦОДД · измерения не подключены',location:{longitude,latitude},status:'unknown',previewUrl:null,streamUrl:localCameraMedia['CODD-'+id]?.src ?? null,fps:null,people:metrics?.people ?? null,density:metrics?.density ?? null,flow:null,entries:null,exits:null,quality:null,congestion:metrics?.congestion ?? null,dataQuality:metrics ? 'demo-manual' : undefined,crossings:null,peopleContext:'unavailable',zone:null,history:[]};
}
export function searchCameraIds(cameras:DashboardCamera[],query:string){
  const key=normalizeCameraId(query);if(!key)return [];
  return cameras.filter(c=>normalizeCameraId(c.id).includes(key));
}
