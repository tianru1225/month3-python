import { createRoot } from "react-dom/client";

import App from "./App";
import PlanPreviewPage from "./PlanPreviewPage";
import "./styles.css";

const root = document.getElementById("root");
if (root === null) throw new Error("root element is missing");

// Keep direct diagnostic links; normal preview navigation lives inside App.
createRoot(root).render(
  window.location.pathname === "/app/plan" ? <PlanPreviewPage /> : <App />,
);