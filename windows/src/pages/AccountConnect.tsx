import { useEffect, useState } from "react";
import { ArrowRight, Check, Copy, ExternalLink, KeyRound, LockKeyhole, MonitorSmartphone, ShieldCheck } from "lucide-react";
import { DEVICE_URL } from "../lib/accountConnect";
import { L } from "../lib/i18n";
import { openExternal } from "../lib/native";

export function DeviceIntro() {
  return <div className="add-body add-oauth">
    <h3>{L("使用设备码授权 ChatGPT")}</h3>
    <p>{L("可在手机或其他浏览器完成授权。请先在 ChatGPT 安全设置中开启设备代码登录。")}</p>
    <div className="add-route">
      <span><KeyRound size={16}/>{L("获取设备码")}</span><ArrowRight size={14}/>
      <span><MonitorSmartphone size={16}/>{L("官网确认")}</span><ArrowRight size={14}/>
      <span><ShieldCheck size={16}/>{L("读取额度")}</span>
    </div>
    <p className="add-privacy"><LockKeyhole size={14}/>{L("官方 CLI 将登录信息保存在独立目录，不会切换工作中的 Codex 账号。")}</p>
  </div>;
}

export function DeviceCode({value}: {value: string}) {
  const [copied, mark] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    if (!copied) return;
    const id = setTimeout(() => mark(false), 2000);
    return () => clearTimeout(id);
  }, [copied]);
  async function copy() {
    try { await navigator.clipboard.writeText(value); mark(true); setProblem(""); }
    catch { setProblem(L("请手动选中并复制设备码。")); }
  }
  return <>
    <p>{L("请用要添加的账号打开以下官网，输入设备码并确认。仅限本人使用，请勿分享。")}</p>
    <div className="add-device-code">
      <code>{value}</code>
      <button type="button" className="ql-button" onClick={() => void copy()}>
        {copied ? <Check size={14}/> : <Copy size={14}/>}{copied ? L("已复制") : L("复制")}
      </button>
    </div>
    <button type="button" className="ql-button add-primary" onClick={() => {
      void openExternal(DEVICE_URL).catch(() => setProblem(L("无法打开浏览器，请手动访问上方网址。")));
    }}>auth.openai.com/codex/device <ExternalLink size={14}/></button>
    {problem && <div role="alert" className="add-warn">{problem}</div>}
  </>;
}
