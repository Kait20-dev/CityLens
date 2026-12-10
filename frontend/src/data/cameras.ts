import type { Camera } from '../types';
export const cameras: Camera[] = [
[347,55.81,37.57,'degraded',6],[348,55.86,37.55,'healthy',9],[349,55.79,37.50,'healthy',8],[350,55.78,37.64,'healthy',9],[351,55.75,37.58,'offline',0],[352,55.72,37.57,'healthy',8],[353,55.69,37.50,'offline',0],[354,55.67,37.40,'healthy',9],[355,55.66,37.72,'healthy',8],[356,55.73,37.70,'degraded',5],[357,55.74,37.43,'healthy',9]
].map(([id,latitude,longitude,status,score]) => ({id:String(id),name:'Камера №'+id,latitude:Number(latitude),longitude:Number(longitude),status:status as Camera['status'],score:Number(score),address:'Демонстрационная точка, Москва',description:'Синтетические координаты и показатели. Реальный источник не подключён.',previewUrl:String(id)==='347'?'/assets/camera-preview.png':null,streamUrl:null,lastUpdated:null,history:[2,5,4,6,8,5,6]}));

