// 深色分享图保留上游配色，浅色面板使用独立色板。
// 颜色存成 0–1 的 RGB，按需要的透明度生成 CSS 颜色（Swift 的 tint.opacity(x)）。
import { getPref } from "../lib/prefs";

export type RGB = readonly [number, number, number];

export const exportTheme = {
  claude: [0.92, 0.52, 0.4],
  codex: [0.42, 0.68, 0.98],
  gemini: [0.62, 0.52, 0.92],
  cursor: [0.72, 0.77, 0.9],
  zed: [0.93, 0.38, 0.3],
  sub2api: [0.18, 0.78, 0.85],
  zai: [0.38, 0.67, 0.98],
  grok: [0.65, 0.68, 0.75],
  grokBot: [0.95, 0.4, 0.64],
  doubaoWork: [0.35, 0.66, 0.98],
  qoder: [0.9, 0.75, 0.35],
  qoderwork: [0.75, 0.65, 0.3],
  qodercli: [0.96, 0.84, 0.45],
  qodercliCN: [0.98, 0.62, 0.35],
  hermes: [0.4, 0.82, 0.6],
  zcode: [0.52, 0.8, 0.34],
  mimocode: [0.95, 0.5, 0.26],
  deveco: [0.0, 0.49, 1.0],
  openclaw: [0.85, 0.45, 0.68],
  pi: [0.74, 0.58, 0.95],
  primeAgent: [0.96, 0.58, 0.28],
  workbuddy: [0.25, 0.78, 0.72],
  workbuddyAI: [0.36, 0.66, 0.94],
  codebuddy: [0.46, 0.58, 0.96],
  deepseekHarness: [0.18, 0.58, 0.94],
  opencode: [0.55, 0.75, 0.9],
  qwencode: [0.48, 0.55, 0.95],
  qwenwork: [0.24, 0.72, 0.68],
  kimicode: [0.2, 0.78, 0.66],
  musecode: [0.1, 0.42, 0.92],
  cmdcode: [0.22, 0.68, 0.32],
  copilot: [0.54, 0.34, 0.90],
  devin: [0.42, 0.47, 0.98],
  minimax: [0.91, 0.25, 0.4],
  orange: [1.0, 0.62, 0.04],
  red: [1.0, 0.27, 0.23],
  green: [0.2, 0.78, 0.35],
  cyan: [0.35, 0.78, 0.98],
} as const satisfies Record<string, RGB>;

function swatch(hex: number): RGB {
  return [((hex >> 16) & 255) / 255, ((hex >> 8) & 255) / 255, (hex & 255) / 255];
}

export const Theme = {
  claude: swatch(0xb54a2a),
  codex: swatch(0x245cef),
  gemini: swatch(0x7250cc),
  cursor: swatch(0x51627b),
  zed: swatch(0xbb362d),
  sub2api: swatch(0x04798b),
  zai: swatch(0x1766b1),
  grok: swatch(0x354462),
  grokBot: swatch(0xb82b68),
  doubaoWork: swatch(0x1d6ab5),
  qoder: swatch(0x966400),
  qoderwork: swatch(0x7f6509),
  qodercli: swatch(0x966008),
  qodercliCN: swatch(0xac510f),
  hermes: swatch(0x087e71),
  zcode: swatch(0x4c7516),
  mimocode: swatch(0xb0480d),
  deveco: swatch(0x0766cd),
  openclaw: swatch(0xab3b76),
  pi: swatch(0x7949b7),
  primeAgent: swatch(0xa6550d),
  workbuddy: swatch(0x077976),
  workbuddyAI: swatch(0x106bac),
  codebuddy: swatch(0x425bc8),
  deepseekHarness: swatch(0x1d66b2),
  opencode: swatch(0x276890),
  qwencode: swatch(0x524ac5),
  qwenwork: swatch(0x117571),
  kimicode: swatch(0x047b60),
  musecode: swatch(0x205dd1),
  cmdcode: swatch(0x267532),
  copilot: swatch(0x7440cb),
  devin: swatch(0x5157c9),
  minimax: swatch(0xc02a53),
  orange: swatch(0xa95805),
  red: swatch(0xc53347),
  green: swatch(0x087e71),
  cyan: swatch(0x036e99),
} as const satisfies Record<keyof typeof exportTheme, RGB>;

export type ThemeColor = keyof typeof Theme;

// Keep exported images independent of the desktop preference.
const darkColours = new Map<RGB, RGB>((Object.keys(Theme) as ThemeColor[]).map(key => [Theme[key], exportTheme[key]]));
export function rgba(color: RGB, alpha = 1): string {
  if (getPref<string>("ql-theme", "light") !== "light") color = darkColours.get(color) ?? color;
  const [r, g, b] = color.map((v) => Math.round(v * 255));
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/** Swift 的 tint.gradient：同色从上到下略微变暗。 */
export function gradient(color: RGB, alpha = 1): string {
  const darker: RGB = [color[0] * 0.85, color[1] * 0.85, color[2] * 0.85];
  return `linear-gradient(180deg, ${rgba(color, alpha)}, ${rgba(darker, alpha)})`;
}

export const exportInk = {
  primary: "rgba(255, 255, 255, 0.97)",
  secondary: "rgba(255, 255, 255, 0.82)",
  tertiary: "rgba(255, 255, 255, 0.58)",
};

export const exportFill = (alpha: number) => `rgba(255, 255, 255, ${alpha})`;

export const T = {
  primary: "var(--ink)", secondary: "var(--secondary)", tertiary: "var(--dim)",
  background: "var(--canvas)", surface: "var(--paper)", border: "var(--edge)",
  accent: "var(--blue)", positive: "var(--positive)",
};

export const fill = (alpha: number) => `rgba(var(--ink-rgb), ${alpha})`;

export const FONT_SIZE_KEY = "panelFontSize";

/** Windows 字体按 CSS 像素适配，并保留原来的小 / 大字号偏好。 */
const fontScale = () => getPref<string>(FONT_SIZE_KEY, "small") === "large" ? 1.12 : 1;

export function fs(points: number): number {
  return Math.max(12, points * 1.18) * fontScale();
}

export function exportFontSize(points: number): number {
  return Math.max(10, points * 1.1 * fontScale());
}

export const CARD_RADIUS = 12;
export const OUTER_PAD = 15;
