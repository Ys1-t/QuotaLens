import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";
import { compactStrings, withEnglishFallback } from "./scripts/compact-strings.mjs";

const host = process.env.TAURI_DEV_HOST;
const repoRoot = fileURLToPath(new URL("../", import.meta.url));

// Optional, build-time only. The Windows portable build uses lossless WebP
// for the three annual templates. The sources and the macOS app stay intact.
function portablePosters(): Plugin {
  const templates = path.join(repoRoot, "Tokei", "Sources", "Tokei", "Resources", "AnnualPosters");
  const loadBuildTool = createRequire(import.meta.url);
  return {
    name: "quotalens-portable-posters",
    enforce: "pre",
    apply: "build",
    async load(id) {
      if (process.env.QUOTALENS_LOSSLESS_POSTERS !== "1" ||
          !/^(peak|tide|vinyl)\.png$/.test(path.basename(id)) ||
          path.dirname(path.resolve(id)) !== templates) return null;
      const sharp = loadBuildTool("sharp");
      const original = fs.readFileSync(id);
      const bytes = await sharp(original).webp({ lossless: true, effort: 6 }).toBuffer();
      if (bytes.length >= original.length) return null;
      const decode = (data: Buffer) => sharp(data).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
      const before = await decode(original), after = await decode(bytes);
      if (before.info.width !== after.info.width || before.info.height !== after.info.height ||
          !before.data.equals(after.data)) throw Error("Poster pixel mismatch: " + path.basename(id));
      const ref = this.emitFile({type: "asset", name: path.basename(id, ".png") + ".webp", source: bytes});
      return "export default import.meta.ROLLUP_FILE_URL_" + ref + ";";
    },
  };
}

/**
 * 单独用浏览器开 vite 调界面时（不经过 Tauri），让 /__tokei/collect 跑一遍仓库里的
 * usage.30s.py，/__tokei/file 只读地取 `~/.tokei/<name>`（额度曲线的历史等），前端照常拿到真实数据。
 * 写文件、凭据这些仍然是空操作。只在 dev server 里生效，不进打包产物。
 */
function devCollector(): Plugin {
  return {
    name: "tokei-dev-collector",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use("/__tokei/file", (req, res) => {
        const name = new URL(req.url ?? "", "http://localhost").searchParams.get("name") ?? "";
        // 与 Rust 侧 store::checked_name 同一规则：只认 ~/.tokei 下的单层文件名。
        if (!/^[A-Za-z0-9_-][A-Za-z0-9._-]{0,79}$/.test(name)) {
          res.statusCode = 400;
          res.end();
          return;
        }
        fs.readFile(path.join(os.homedir(), ".tokei", name), (err, data) => {
          res.statusCode = err ? 404 : 200;
          res.setHeader("Content-Type", "text/plain; charset=utf-8");
          res.end(err ? "" : data);
        });
      });
      server.middlewares.use("/__tokei/collect", (req, res) => {
        const url = new URL(req.url ?? "", "http://localhost");
        const args = url.searchParams.getAll("arg");
        const python = process.env.TOKEI_PYTHON || (process.platform === "win32" ? "python" : "python3");
        const child = spawn(python, [path.join(repoRoot, "usage.30s.py"), ...args], {
          env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
        });
        const out: Buffer[] = [];
        const err: Buffer[] = [];
        child.stdout.on("data", (chunk: Buffer) => out.push(chunk));
        child.stderr.on("data", (chunk: Buffer) => err.push(chunk));
        child.on("close", (code) => {
          res.statusCode = code === 0 ? 200 : 500;
          res.setHeader("Content-Type", "text/plain; charset=utf-8");
          res.end(Buffer.concat(code === 0 ? out : err));
        });
      });
    },
  };
}

// Preserve the same lazy, one-file-per-language imports used in development.
function compactDictionaries(): Plugin {
  return {
    name: "tokei-compact-dictionaries",
    apply: "build",
    config: () => ({ define: { __TOKEI_BUNDLED_ENGLISH__: "true" } }),
    enforce: "pre",
    load(id) {
      if (!id.endsWith(".lproj/Localizable.strings?raw")) return;
      const file = id.slice(0, -"?raw".length);
      this.addWatchFile(file);
      const source = fs.readFileSync(file, "utf8");
      let text: string;
      if (["ja.lproj", "ko.lproj", "fr.lproj"].includes(path.basename(path.dirname(file)))) {
        const english = path.resolve(path.dirname(file), "../en.lproj/Localizable.strings");
        this.addWatchFile(english);
        text = withEnglishFallback(fs.readFileSync(english, "utf8"), source);
      } else {
        text = compactStrings(source);
      }
      // Keep translations lazy and within the WebView's startup transfer
      // budget. Native DecompressionStream is available in supported WebView2.
      return "export default " + JSON.stringify("gzip:" + gzipSync(text, { level: 9 }).toString("base64"));
    },
  };
}

// https://vite.dev/config/
export default defineConfig(() => ({
  plugins: [react(), compactDictionaries(), portablePosters(), devCollector()],
  clearScreen: false,
  build: { manifest: true },
  server: {
    port: 1420,
    strictPort: true,
    host: host || false,
    hmr: host ? { protocol: "ws", host, port: 1421 } : undefined,
    watch: { ignored: ["**/src-tauri/**"] },
    // 词表直接读 Mac 版的 Tokei/Localization，在仓库根目录下。
    fs: { allow: [repoRoot] },
  },
}));
