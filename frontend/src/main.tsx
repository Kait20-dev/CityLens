import { createRoot } from "react-dom/client";
import DashboardApp from "./dashboard/DashboardApp";
import "maplibre-gl/dist/maplibre-gl.css";
const root = document.getElementById("root");
if (!root) throw new Error("Missing root element");
createRoot(root).render(<DashboardApp />);
