// 数据面板专用的动画与滚动条样式（不改全局 styles.css），由 DashboardPage 挂一次。
// dash-badge-*：新解锁的成就徽章轻弹入（spring response 0.45 / damping 0.5）+ 金光扫过（BadgeView）；
const CSS = `
.dash-layout {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 12px;
  container: dashboard / inline-size;
}
.dash-panels {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 350px), 1fr));
  gap: 12px;
}
.dash-panels > div, .dash-surface {
  min-width: 0;
  padding: 14px;
  border-radius: 12px;
  background: var(--paper);
  border: 1px solid var(--edge);
  box-shadow: inset 0 1px 0 var(--soft);
}
.dash-stats { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }
@container dashboard (max-width: 565px) {
  .dash-stats { grid-template-columns: repeat(6, minmax(0, 1fr)); }
  .dash-stats > div { grid-column: span 2; }
  .dash-stats > div:nth-child(n+4) { grid-column: span 3; }
}
@container dashboard (max-width: 335px) {
  .dash-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dash-stats > div, .dash-stats > div:nth-child(n+4) { grid-column: auto; }
  .dash-stats > div:nth-child(5) { grid-column: 1 / -1; }
}
.dash-hscroll {
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: thin;
  scrollbar-color: color-mix(in srgb, var(--dim) 44%, transparent) transparent;
}
.dash-hscroll::-webkit-scrollbar { height: 6px; }
.dash-hscroll::-webkit-scrollbar-thumb { background: color-mix(in srgb, var(--dim) 44%, transparent); border-radius: 3px; }
.dash-hscroll::-webkit-scrollbar-track { background: transparent; }

.dash-cell { transition: box-shadow 0.2s ease-out; }

.dash-bar { transition: width 0.22s ease-in-out, height 0.22s ease-in-out; }

@keyframes dash-badge-pop {
  0% { transform: scale(0.7); }
  45% { transform: scale(1.08); }
  70% { transform: scale(0.97); }
  85% { transform: scale(1.015); }
  100% { transform: scale(1); }
}
@keyframes dash-badge-shimmer {
  from { left: -130%; }
  to { left: 130%; }
}

.dash-recap, .dash-recap > div:first-child {
  display: flex; align-items: center; flex-wrap: wrap; gap: 7px;
}
.dash-recap { justify-content: space-between; gap: 10px; }
.dash-recap > div:first-child { font-size: .8rem; }
.dash-recap b { font: 600 1.75rem/1.2 Cambria, Georgia, var(--display); margin-left: 6px; }
.dash-recap span { color: var(--secondary); font-size: .75rem; }
.dash-recap span + span { margin-left: 5px; }
@keyframes dash-fade-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
`;

export function DashboardStyles() {
  return <style>{CSS}</style>;
}
