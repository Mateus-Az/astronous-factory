import { useLocale } from "@/hooks/use-locale.ts";
import type { ReactNode } from "react";

export type StageProgress = "pending" | "running" | "done" | "waiting";

const GLYPHS: Record<StageProgress, ReactNode> = {
  pending: <circle cx="7" cy="7" r="5.75" className="stroke-mute/60" strokeDasharray="2 2.2" />,
  running: (
    <g className="origin-center animate-spin">
      <circle cx="7" cy="7" r="5.75" className="stroke-machine/25" strokeWidth="1.5" />
      <path d="M7 1.25A5.75 5.75 0 0 1 12.750 7" className="stroke-machine" strokeWidth="1.5" strokeLinecap="round" />
    </g>
  ),
  done: (
    <>
      <circle cx="7" cy="7" r="6.5" className="fill-passed/15 stroke-passed/45" />
      <path d="M4.400 7.150 6.200 8.900 9.600 5.400" className="stroke-passed" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </>
  ),
  waiting: (
    <>
      <circle cx="7" cy="7" r="6.5" className="fill-person/15 stroke-person/45" />
      <path d="M5.600 4.800v4.400M8.400 4.800v4.400" className="stroke-person" strokeWidth="1.4" strokeLinecap="round" />
    </>
  ),
};

export function StageIcon({ progress }: { progress: StageProgress }) {
  const { simulation } = useLocale();
  return (
    <svg role="img" aria-label={simulation.progress[progress]} viewBox="0 0 14 14" fill="none" className="size-4 shrink-0">
      {GLYPHS[progress]}
    </svg>
  );
}
