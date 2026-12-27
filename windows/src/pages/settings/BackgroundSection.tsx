import { useEffect, useState } from "react";
import { call, inTauri } from "../../lib/collector";
import { L } from "../../lib/i18n";
import { accountTooltip, type BackgroundInfo, lightBackground, LIGHT_KEY, SAVE_ERROR, TOOLTIP_KEY } from "../../lib/desktopBackground";
import { ALERT_KEY, threshold } from "../../lib/quickQuota";
import { getPref, setPref, usePrefsVersion } from "../../lib/prefs";
import { Note, Segmented, SettingsSection, StackedValue, ToggleRow } from "./controls";

function lastCheck(at: number) {
  const d = new Date(at * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map(n => String(n).padStart(2, "0")).join(":");
}

export function BackgroundSection() {
  usePrefsVersion([LIGHT_KEY, TOOLTIP_KEY, ALERT_KEY, "menuBarContent"]);
  const [info, setInfo] = useState<BackgroundInfo | null>(null);
  const [failed, setFailed] = useState(false);
  const light = lightBackground();
  const tip = accountTooltip();
  const limit = threshold(getPref(ALERT_KEY, 20));

  useEffect(() => {
    if (!inTauri) return;
    let disposed = false;
    const reload = () => void call<BackgroundInfo>("background_status")
      .then(s => { if (!disposed && s) setInfo(s); })
      .catch(() => { if (!disposed) setInfo(null); });
    const error = () => setFailed(true);
    const saved = () => { setFailed(false); reload(); };
    reload();
    window.addEventListener("quotalens:heartbeat", reload);
    window.addEventListener("quotalens:preferences", saved);
    window.addEventListener(SAVE_ERROR, error);
    return () => {
      disposed = true;
      window.removeEventListener("quotalens:heartbeat", reload);
      window.removeEventListener("quotalens:preferences", saved);
      window.removeEventListener(SAVE_ERROR, error);
    };
  }, []);

  return <SettingsSection icon="clock" title={L("后台与速览")}>
    <ToggleRow title={L("轻量后台")} on={light} onChange={next => setPref(LIGHT_KEY, next)} />
    <Note>{light ? L("关窗约 25 秒后释放界面内存，有未完成操作时会保留。托盘每分钟核对身份，约每 5 分钟同步本机用量。")
      : L("保留主窗口以便快速打开。后台每分钟检查用量和账号身份。")}</Note>
    {info && <Note><span role="status">{info.failed ? L("上次身份检查失败，将自动重试")
      : info.lastSuccess ? L("最近一次身份检查 %@", lastCheck(info.lastSuccess)) : L("正在等待首次身份检查")}</span></Note>}
    <ToggleRow title={L("托盘悬停显示当前账号额度")} on={tip} onChange={next => setPref(TOOLTIP_KEY, next)} />
    <Note>{tip ? L("仅显示未隐藏的当前账号，不显示邮箱。联网查额由账号页的自动刷新开关控制。")
      : L("使用下方托盘显示设置。轻量后台释放窗口后保留上次读数。")}</Note>
    <StackedValue title={L("低额度阈值")}>
      <Segmented label={L("低额度阈值")} value={String(limit)}
        options={[{ value:"0", label:L("关闭") },{ value:"10", label:"10%" },{ value:"20", label:"20%" },{ value:"30", label:"30%" }]}
        onChange={v => setPref(ALERT_KEY, threshold(Number(v)))}/>
    </StackedValue>
    {(failed || (info && (info.light !== light || info.accountTip !== tip))) &&
      <Note><span role="alert">{L("尚未同步到托盘，请重新切换设置。")}</span></Note>}
  </SettingsSection>;
}
