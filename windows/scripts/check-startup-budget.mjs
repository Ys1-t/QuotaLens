// Include the default subscription screen and the quick surface, even though both load lazily.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const dist = fileURLToPath(new URL("../dist/", import.meta.url));
const manifest = JSON.parse(fs.readFileSync(path.join(dist, ".vite/manifest.json"), "utf8"));
function graph(roots) {
  const seen = new Set();
  const visit = (key) => {
    if (seen.has(key)) return;
    if (!manifest[key]) throw new Error(`Missing startup module: ${key}`);
    seen.add(key);
    for (const dependency of manifest[key].imports ?? []) visit(dependency);
  };
  roots.forEach(visit);
  return seen;
}
const roots = ["index.html", "src/App.tsx", "src/pages/settings/collectorConfig.ts", "src/pages/Accounts.tsx"];
const initial = graph(roots);
const quickKey = "src/pages/QuickPanel.tsx";
const quick = graph(["index.html", quickKey]);
const quickFiles = new Set([...quick].map(key => manifest[key].file));
const quickSize = [...quickFiles].reduce((n,file) => n + fs.statSync(path.join(dist,file)).size,0);
if (quickSize > 300 * 1024 || quick.has("src/App.tsx") || quick.has("src/pages/CardsPage.tsx")) {
  throw new Error("The tray must open without loading the main dashboard or the tool registry");
}
const quickCSS = manifest[quickKey].css?.filter(file=>file.includes("QuickPanel-")) ?? [];
const entryScript = fs.readFileSync(path.join(dist,manifest["index.html"].file),"utf8");
if (!quickCSS.length || !quickCSS.every(file=>entryScript.includes(file))) {
  throw new Error("The tray stylesheet must also be preloaded by the entry script");
}
console.log(`quick zh: ${(quickSize / 1024).toFixed(1)} KiB / 300 KiB`);
for (const key of [quickKey, "src/pages/CardsPage.tsx", "src/pages/Settings.tsx", "src/pages/Dashboard.tsx", "src/pages/dashboard/year/YearWrapped.tsx", "src/pages/ToolTokenTrends.tsx", "src/pages/QuotaHistory.tsx", "src/lib/share.tsx"]) {
  if (initial.has(key)) throw new Error(`Startup eagerly loads ${key}`);
}
for (const key of initial) {
  if (manifest[key].assets?.some(file => file.includes("/moments-"))) {
    throw new Error("The annual timeline must load only in the reader");
  }
}
if (manifest["src/pages/Projects.tsx"]) throw new Error("The standalone build must not include the project trail");
const dictionary = (lang) => {
  const key = Object.keys(manifest).find((key) => key.includes(`/${lang}.lproj/`));
  if (!key) throw new Error(`Missing ${lang} language asset`);
  return key;
};
for (const lang of ["zh", "zh-Hant", "zh-Hant-HK", "en", "fr", "ja", "ko"]) {
  const languages = lang === "zh" ? [] : [dictionary(lang)];
  if (lang === "zh-Hant-HK") languages.push(dictionary("zh-Hant"));
  // fr/ja/ko already include missing English strings from the production plugin.
  const scripts = graph([...roots, ...languages]);
  const files = [...new Set([...scripts].map((key) => manifest[key].file))];
  const bytes = files.reduce((total, file) => total + fs.statSync(path.join(dist, file)).size, 0);
  const budget = (lang === "zh" ? 400 : lang === "en" ? 450 : 500) * 1024;
  console.log(`startup ${lang}: ${(bytes / 1024).toFixed(1)} KiB / ${budget / 1024} KiB`);
  if (bytes > budget) throw new Error(`${lang} startup JavaScript exceeds its budget`);
}
