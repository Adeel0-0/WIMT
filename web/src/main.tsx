import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
// Noto Sans: the typeface of UX4G, the Government of India design system. Bundled (OFL-1.1), no external font CDN.
import "@fontsource-variable/noto-sans";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
