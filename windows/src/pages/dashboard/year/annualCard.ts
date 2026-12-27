import { L } from "../../../lib/i18n";
import { human, tokenCompanion } from "../../../lib/fmt";
import { money } from "../../../lib/subscription";
import type { Annual } from "./annual";
import logo from "../../../../src-tauri/icons-ql/128x128.png";

/** Use the same bundled bitmap as the panel. A decode failure must never
 * prevent exporting a yearly report, even on an older WebView. */
export async function annualLogo() {
  const image = new Image();
  image.src = logo;
  try { await image.decode(); return image; }
  catch { return undefined; }
}

// Render an allowlist of aggregates. Never copy a screenshot of the app:
// model aliases, projects, workspaces and personal payment data stay local.
export function annualCard(data:Annual, showCost:boolean, mark?:CanvasImageSource) {
  const canvas=document.createElement("canvas");
  canvas.width=1080;canvas.height=1350;
  const context=canvas.getContext("2d");
  if (!context) throw Error("Canvas unavailable");
  const c=context;
  const ink="#292722", grey="#736b5e", rust="#a04426", line="#d9d3c7", green="#3b705e";
  const colors=["#ece8de","#f4daca","#e9ae8e","#d8815a","#bd5c39","#993d21"];
  function text(value:string,x:number,y:number,size:number,color=ink,weight=500,limit=940,right=false,serif=false) {
    c.font=weight+" "+size+'px '+(serif?'Georgia, ':'')+'"Segoe UI","Microsoft YaHei UI",sans-serif';
    c.fillStyle=color;c.textAlign=right?"right":"left";
    c.fillText(value,x,y,limit);
  }
  function block(x:number,y:number,w:number,h:number,color:string,r=0) {
    c.fillStyle=color;c.beginPath();c.roundRect(x,y,w,h,r);c.fill();
  }
  block(0,0,1080,1350,"#faf8f1");
  if (mark) c.drawImage(mark,66,65,66,66);
  text("QuotaLens",mark?141:72,111,39,ink,700,500,false,true);
  text(L("%@ 年度用量报告",data.year),1008,108,29,rust,600,520,true);
  block(72,164,936,2,line);
  text(L("年度 Token 总量"),72,247,30,grey);
  text(human(data.total),66,390,149,ink,600,730);
  const companion=tokenCompanion(data.total);
  if (companion) text("≈ "+companion,1008,380,34,grey,500,260,true);
  const show=showCost && data.cost;
  const columns=[ [L("活跃天数"), L("%@ 天",data.days)], [L("最长连续使用"), L("%@ 天",data.longest)],
    show ? [data.partial?L("API 美元估值（部分）"):L("API 等价估值"), money(data.cost)] :
      [L("单日最高")+(data.peak?" · "+data.peak.date.slice(5):""), data.peak?human(data.peak.tokens!):"—"] ];
  columns.forEach(([name,value],i)=>{
    text(name,72+i*316,489,26,grey,500,290);text(value,72+i*316,554,49,i===2?rust:ink,600,302);
  });
  block(72,608,936,2,line);
  text(L("月度用量")+"  /  Token",72,680,31,ink,600);
  const max=Math.max(1,...data.months);
  data.months.forEach((n,i)=>{
    const h=Math.max(n?5:2,181*n/max);
    block(80+i*78,902-h,57,h,n===max?rust:n?green:line,Math.min(8,h/2));
    text(String(i+1).padStart(2,"0"),92+i*78,944,24,grey);
  });
  text(L("每日用量"),72,1030,31,ink,600);
  const step=936/data.weeks;
  for (const d of data.dates) {
    if(d.tokens==null) continue;
    const index=d.index+data.offset;
    block(72+Math.floor(index/7)*step,1070+index%7*step,step-3,step-3,colors[d.level],3);
  }
  block(72,1242,936,2,line);
  text(!data.complete?L("月度和日历仅含已知明细"):show?L("按 API 单价估算"):L("这台设备"),72,1297,24,grey,500,510);
  text(data.year+".01.01  —  "+(data.through?.replace(/-/g,".")||"—"),1008,1297,24,grey,500,408,true);
  return canvas;
}
