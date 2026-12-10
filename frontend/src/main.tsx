import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { MapView } from './components/MapView';
import { CameraSidebar } from './components/CameraSidebar';
import { cameras } from './data/cameras';
import 'maplibre-gl/dist/maplibre-gl.css';
import './style.css';
function App() {
 const [selected,setSelected]=useState<string|null>('347');
 const camera=cameras.find(c=>c.id===selected);
 return <main className="app"><div className="map-region"><MapView selected={selected} onSelect={setSelected}/><span className="demo-label">Демонстрационные камеры</span></div>{camera&&<CameraSidebar camera={camera} onClose={()=>setSelected(null)}/>}</main>;
}
const root=document.getElementById('root');
if(!root)throw new Error('Missing root element');
createRoot(root).render(<App/>);

