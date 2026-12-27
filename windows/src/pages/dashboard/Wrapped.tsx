// 数据面板回顾和本机活跃时段。
import {
  Banknote,
  Calendar,
  ChevronDown,
  ChevronUp,
  CircleDollarSign,
  ClockCheck,
  Crosshair,
  Crown,
  Diamond,
  Flame,
  Grid2x2,
  Grid3x3,
  Hexagon,
  LayoutPanelLeft,
  MoonStar,
  Repeat,
  Sparkles,
  Sunrise,
  Umbrella,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import * as Fmt from "../../lib/fmt";
import { data as translateData, L } from "../../lib/i18n";
import { getPref, setPref } from "../../lib/prefs";
import { Icon } from "../../ui/Icon";
import { fill, fs, rgba, T, Theme, type RGB } from "../../ui/theme";
import { SectionTitle } from "./Sections";
import { WRAPPED_PERIODS, wrappedPeriodLabel, type WrappedAchievement, type WrappedData, type WrappedPeakDay, type WrappedPeriod } from "./types";

const MONO = "var(--mono)";

const SEEN_KEY = "seenAchievements";

function seenSet(): Set<string> {
  const stored = getPref<unknown>(SEEN_KEY, []);
  return new Set(Array.isArray(stored) ? stored.filter((item): item is string => typeof item === "string") : []);
}

function markSeen(titles: string[]) {
  const seen = seenSet();
  titles.forEach((title) => seen.add(title));
  setPref(SEEN_KEY, Array.from(seen));
}

/** Prefer compact token units whenever the original count is available. */
function displayDesc(a: WrappedAchievement): string {
  if (a.tokens != null && a.tokens_template) return L(a.tokens_template, Fmt.human(a.tokens));
  return translateData(a.desc);
}

// 采集器给的成就图标是 SF Symbols 名，这里映射到 lucide。
const ACHIEVEMENT_ICONS: Record<string, LucideIcon> = {
  "crown.fill": Crown,
  "hexagon.fill": Hexagon,
  "diamond.fill": Diamond,
  diamond: Diamond,
  "dollarsign.circle.fill": CircleDollarSign,
  "banknote.fill": Banknote,
  banknote: Banknote,
  "flame.fill": Flame,
  "bolt.fill": Zap,
  "square.grid.3x3.fill": Grid3x3,
  "square.grid.2x2.fill": Grid2x2,
  scope: Crosshair,
  "rectangle.3.group.fill": LayoutPanelLeft,
  "clock.badge.checkmark.fill": ClockCheck,
  "repeat.circle.fill": Repeat,
  "repeat.circle": Repeat,
  "moon.stars.fill": MoonStar,
  "sunrise.fill": Sunrise,
  "beach.umbrella.fill": Umbrella,
  calendar: Calendar,
};

function AchievementIcon({ name, size }: { name: string; size: number }) {
  const Component = ACHIEVEMENT_ICONS[name];
  if (Component) return <Component size={size} color={T.accent} strokeWidth={2.6} />;
  return <Icon name={name} size={size} color={T.accent} strokeWidth={2.6} />;
}

/** "2026-07-21" → 「7月21日」；格式不对原样返回。 */
function peakDate(s: string): string {
  const parts = s.split("-");
  if (parts.length !== 3) return s;
  const m = Number(parts[1]);
  const d = Number(parts[2]);
  if (!Number.isInteger(m) || !Number.isInteger(d) || parts[1] === "" || parts[2] === "") return s;
  return L("%@月%@日", m, d);
}

const shortDate = (s: string) => (s.length >= 10 ? s.slice(-5) : s);

/** 一行放不下时把字缩小，最多缩到 60%（lineLimit(1).minimumScaleFactor(0.6)）。 */
function FitText({ text, size, style }: { text: string; size: number; style?: CSSProperties }) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => {
      el.style.fontSize = `${size}px`;
      const ratio = el.scrollWidth > el.clientWidth && el.scrollWidth > 0 ? el.clientWidth / el.scrollWidth : 1;
      el.style.fontSize = `${size * Math.max(0.6, ratio)}px`;
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text, size]);
  return (
    <span
      ref={ref}
      title={text}
      style={{
        display: "block",
        minWidth: 0,
        flex: "1 1 auto",
        whiteSpace: "nowrap",
        overflow: "hidden",
        textOverflow: "ellipsis",
        fontSize: size,
        ...style,
      }}
    >
      {text}
    </span>
  );
}

export function PeriodPicker({ period, onChange }: { period: WrappedPeriod; onChange: (p: WrappedPeriod) => void }) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", padding: 2, borderRadius: 10, background: fill(0.06), maxWidth: "100%" }}>
      {WRAPPED_PERIODS.map((p) => {
        const on = p === period;
        return (
          <button
            key={p}
            className="plain"
            aria-pressed={on}
            onClick={() => {
              if (p !== period) onChange(p);
            }}
            style={{
              fontSize: fs(9),
              fontWeight: on ? 700 : 500,
              color: on ? T.accent : T.secondary,
              padding: "3px 7px",
              borderRadius: 8,
              background: on ? "var(--blue-bg)" : "transparent",
              whiteSpace: "nowrap",
              transition: "background 0.2s, color 0.2s",
            }}
          >
            {wrappedPeriodLabel(p)}
          </button>
        );
      })}
    </div>
  );
}

function Hero({ d, period, onPeriodChange }: { d: WrappedData; period: WrappedPeriod; onPeriodChange: (p: WrappedPeriod) => void }) {
  return <div className="dash-recap dash-surface">
    <div><Sparkles size={15} color={T.accent}/><strong>{L("回顾")}</strong>
      <b title={Fmt.grouped(d.total_tokens)+" Tokens"}>{Fmt.human(d.total_tokens)}</b><span>Tokens</span>
      {d.first_day && <span>{period === "all" ? L("自 %@", d.first_day) : d.first_day}</span>}
      {d.active_days > 0 && <span>{L("· %@ 天活跃", d.active_days)}</span>}
    </div>
    <PeriodPicker period={period} onChange={onPeriodChange} />
  </div>;
}

function Chip({ label, value, tint, alpha = 1, icon }: { label: string; value: string; tint: RGB; alpha?: number; icon?: LucideIcon }) {
  const ChipIcon = icon;
  return (
    <div
      style={{
        flex: "1 1 0",
        minWidth: 0,
        display: "flex",
        flexDirection: "column",
        gap: 3,
        padding: "7px 9px",
        borderRadius: 11,
        background: T.surface,
        border: `1px solid ${T.border}`,
      }}
    >
      <span style={{ fontSize: fs(9), fontWeight: 500, color: rgba(tint), whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
        {label}
      </span>
      <div style={{ display: "flex", alignItems: "center", gap: 3, minWidth: 0 }}>
        {ChipIcon && <ChipIcon size={fs(10)} color={rgba(tint, alpha)} strokeWidth={2.8} style={{ flex: "none" }} />}
        <FitText text={value} size={fs(12.5)} style={{ fontWeight: 700, color: T.primary }} />
      </div>
    </div>
  );
}

function StatChips({ d }: { d: WrappedData }) {
  const avg = d.active_days > 0 ? d.total_cost / d.active_days : 0;
  return (
    <div className="dash-stats">
      <Chip label={L("API 估价")} value={d.total_cost || d.cost_cny ? Fmt.nativeMoney(d.total_cost, d.cost_cny) : "—"} tint={Theme.claude} />
      <Chip label={L("连续")} value={L("%@ 天", d.streak_cur)} tint={Theme.hermes} icon={Flame} />
      <Chip label={L("活跃日均估价")} value={d.active_days && (avg || d.cost_cny) ? Fmt.nativeMoney(avg, (d.cost_cny ?? 0) / d.active_days) : "—"} tint={Theme.gemini} />
      <Chip label={L("峰值日")} value={shortDate(d.busiest.date) || "—"} tint={Theme.red} alpha={0.85} />
      <Chip label={L("用量最高的模型")} value={translateData(d.top_model.name)} tint={Theme.codex} />
    </div>
  );
}

function PeakDaysSection({ peaks }: { peaks: WrappedPeakDay[] }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
      <SectionTitle>{L("巅峰日")}</SectionTitle>
      <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
        {peaks.slice(0, 3).map((p, i) => (
          <div
            key={p.date}
            style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 9px", borderRadius: 10, background: fill(0.05), minWidth: 0 }}
          >
            <span
              style={{
                width: 18,
                height: 18,
                borderRadius: 9,
                display: "grid",
                placeItems: "center",
                flex: "none",
                fontSize: fs(10),
                fontWeight: 700,
                color: i === 0 ? T.accent : T.secondary,
                background: i === 0 ? "var(--blue-bg)" : T.border,
              }}
            >
              {i + 1}
            </span>
            <span style={{ fontSize: fs(11.5), fontWeight: 600, color: T.primary, whiteSpace: "nowrap", flex: "none" }}>{peakDate(p.date)}</span>
            <span style={{ fontSize: fs(9.5), fontFamily: MONO, color: T.secondary, whiteSpace: "nowrap", flex: "none" }}>{Fmt.human(p.tokens)}</span>
            <div style={{ flex: 1, minWidth: 6 }} />
            {p.projects && p.projects.length > 0 && (
              <span
                title={p.projects.join(" · ")}
                style={{ fontSize: fs(9), color: T.tertiary, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", minWidth: 0, flex: "0 1 auto" }}
              >
                {p.projects.join(" · ")}
              </span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

/** 成就徽章：新解锁时轻弹入 + 金光扫过（只在挂上时判断一次是否「新」）。 */
function Badge({ a, isNew, delay }: { a: WrappedAchievement; isNew: boolean; delay: number }) {
  const [animate] = useState(isNew);
  const desc = displayDesc(a);
  return (
    <div
      style={{
        position: "relative",
        display: "flex",
        alignItems: "center",
        gap: 8,
        padding: "7px 9px",
        borderRadius: 10,
        background: fill(0.05),
        overflow: "hidden",
        minWidth: 0,
        animation: animate ? `dash-badge-pop 0.6s ease-out ${delay}s both` : undefined,
      }}
    >
      <span
        style={{
          width: 26,
          height: 26,
          borderRadius: 13,
          display: "grid",
          placeItems: "center",
          flex: "none",
          background: "var(--blue-bg)",
          border: `1px solid ${T.border}`,
        }}
      >
        <AchievementIcon name={a.icon} size={fs(12)} />
      </span>
      <div style={{ display: "flex", flexDirection: "column", gap: 1, minWidth: 0 }}>
        <span style={{ fontSize: fs(11.5), fontWeight: 700, color: T.primary, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {translateData(a.title)}
        </span>
        <span title={desc} style={{ fontSize: fs(9), color: T.tertiary, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          {desc}
        </span>
      </div>
      {animate && (
        <span
          style={{
            position: "absolute",
            top: 0,
            bottom: 0,
            left: "-130%",
            width: "45%",
            pointerEvents: "none",
            background: "linear-gradient(90deg, transparent, var(--blue-bg), transparent)",
            mixBlendMode: "plus-lighter",
            animation: `dash-badge-shimmer 0.8s ease-in-out ${delay + 0.1}s both`,
          }}
        />
      )}
    </div>
  );
}

function AchievementsSection({ d }: { d: WrappedData }) {
  const [expanded, setExpanded] = useState(false);
  const limit = 10;
  const hasMore = d.achievements.length > limit;
  const shown = expanded || !hasMore ? d.achievements : d.achievements.slice(0, limit);
  const seen = seenSet();
  const Chevron = expanded ? ChevronUp : ChevronDown;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
        <SectionTitle>{L("成就")}</SectionTitle>
        <span
          style={{
            fontSize: fs(9.5),
            fontWeight: 700,
            color: rgba(Theme.claude),
            padding: "1px 5px",
            borderRadius: 999,
            background: rgba(Theme.claude, 0.14),
          }}
        >
          {d.achievements.length}
        </span>
        <div style={{ flex: 1 }} />
        {hasMore && (
          <button className="plain" onClick={() => setExpanded((v) => !v)} style={{ display: "flex", alignItems: "center", gap: 3, color: T.tertiary }}>
            <span style={{ fontSize: fs(10), fontWeight: 500 }}>{expanded ? L("收起") : L("展开全部")}</span>
            <Chevron size={fs(8)} strokeWidth={3} />
          </button>
        )}
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 7 }}>
        {shown.map((a, i) => (
          <Badge key={a.title} a={a} isNew={!seen.has(a.title)} delay={i * 0.07} />
        ))}
      </div>
    </div>
  );
}

function RhythmSection({ d }: { d: WrappedData }) {
  const top = d.hours.length ? Math.max(...d.hours) : 0;
  const maxH = Math.max(d.hours.length ? top : 1, 1);
  const peak = d.hours.length ? d.hours.indexOf(top) : -1;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div style={{ display: "flex", alignItems: "center" }}>
        <SectionTitle>{L("活跃时段")}</SectionTitle>
        <div style={{ flex: 1 }} />
        {peak >= 0 && (
          <span style={{ fontSize: fs(9.5), fontFamily: MONO, color: T.tertiary }}>{L("高峰 %@", `${String(peak).padStart(2, "0")}:00`)}</span>
        )}
      </div>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 2, height: 48 }}>
        {Array.from({ length: 24 }, (_, h) => {
          const v = h < d.hours.length ? d.hours[h] : 0;
          const ratio = v / maxH;
          return (
            <div
              key={h}
              className="dash-bar"
              style={{
                flex: "1 1 0",
                minWidth: 0,
                height: Math.max(2, 48 * ratio),
                borderRadius: 2,
                background: h === peak ? T.accent : rgba(Theme.codex, 0.32),
              }}
            />
          );
        })}
      </div>
      <div style={{ display: "flex", justifyContent: "space-between" }}>
        {[0, 6, 12, 18, 23].map((h) => (
          <span key={h} style={{ fontSize: fs(8), fontFamily: MONO, color: T.tertiary }}>
            {h}
          </span>
        ))}
      </div>
    </div>
  );
}

export function WrappedView({
  data,
  period,
  onPeriodChange,
}: {
  data: WrappedData;
  period: WrappedPeriod;
  onPeriodChange: (p: WrappedPeriod) => void;
}) {
  const appearData = useRef(data);

  useEffect(() => {
    const titles = appearData.current.achievements.map((a) => a.title);
    if (!titles.length) return;
    const timer = window.setTimeout(() => markSeen(titles), 1800);
    return () => window.clearTimeout(timer);
  }, []);

  const peaks = data.peak_days ?? [];
  return (
    <div style={{ position: "relative", display: "flex", flexDirection: "column", gap: 12 }}>
      <Hero d={data} period={period} onPeriodChange={onPeriodChange} />
      <StatChips d={data} />
      <div className="dash-panels">
        {peaks.length > 0 && <PeakDaysSection peaks={peaks} />}
        <RhythmSection d={data} />
      </div>
      {data.achievements.length > 0 && <div className="dash-surface"><AchievementsSection d={data} /></div>}
    </div>
  );
}
