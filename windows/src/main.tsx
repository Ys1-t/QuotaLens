import React from "react";
import ReactDOM from "react-dom/client";
import "./styles.css";
import { isQuickSurface } from "./lib/surface";
import { prepareLanguage } from "./lib/i18n";
import { getPref } from "./lib/prefs";

document.documentElement.dataset.theme = getPref<string>("ql-theme", "light") === "light" ? "light" : "dark";

// 界面立即渲染；首次采集和活跃统计仍等配置同步，保持隐私开关的启动顺序。
const languageReady = prepareLanguage();
const collectorReady = isQuickSurface ? languageReady : languageReady
  .then(() => import("./pages/settings/collectorConfig"))
  .then(({ syncCollectorConfigOnLaunch }) => syncCollectorConfigOnLaunch());
void collectorReady.catch(console.error);
// Keep the two lazy imports separate. A conditional inside one import
// factory can cause Vite to preload only the main window's stylesheet.
const App = isQuickSurface
  ? React.lazy(() => languageReady.then(() => import("./pages/QuickPanel")))
  : React.lazy(() => languageReady.then(() => import("./App")));
ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
    <React.StrictMode>
      <React.Suspense fallback={<div className="page-loading" role="status"><span className="spinner" /><span>QuotaLens</span></div>}>
        <App collectorReady={collectorReady} />
      </React.Suspense>
    </React.StrictMode>,
);
