import type { Platform } from "../lib/accountUsage";
import openAiMark from "./openai.svg";

export default function PlatformMark({ platform }: { platform: Platform }) {
  return <span className={"aq-provider " + platform} aria-hidden="true">
    {platform === "codex" ? <img src={openAiMark} width={22} height={22} alt="" /> :
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
      <g strokeLinecap="round" strokeWidth="3.15">
        <path d="M3 18C8 18 7.8 5 12 5" stroke="#2975ff"/>
        <path d="M12 5C16.2 5 16 18 21 18" stroke="#00b897"/>
        <path d="M9.5 9.1Q12 1 14.5 9.1" stroke="#6064ec"/>
      </g>
    </svg>}
  </span>;
}
