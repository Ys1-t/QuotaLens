// Only model identifiers and short display names can cross this boundary.
// In particular, group/* identifies a router, not the model it served.
export function modelLabel(value: unknown): string {
  if (typeof value !== "string" || value.length > 100) return "";
  const text = value.trim();
  if (/^(?:group|users?|home|private|tmp)\//i.test(text) || /\.\.|\b(?:sk-|Bearer )|[\da-f]{24}/i.test(text)) return "";
  if (/^(unknown(?:[ _-]model)?|none|null|n\/a|synthetic|合成|未知|未知模型|未归属|路由模型未识别)$/i.test(text)) return ""; // l10n-ignore
  return /^(?:[a-z0-9._-]+\/)?[\p{L}\p{N}][\p{L}\p{N} ._()+:-]*$/iu.test(text) ? text : "";
}
