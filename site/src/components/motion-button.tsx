import { useLocale } from "@/hooks/use-locale.ts";
import { useMotion } from "@/hooks/use-motion.ts";
import { cn } from "@/lib/utils";

/** Stops or starts everything that moves on its own. Required next to any automatic motion longer than five seconds. */
export function MotionButton({ className }: { className?: string }) {
  const { isMoving, toggle } = useMotion();
  const { common } = useLocale();
  return (
    <button type="button" onClick={toggle} className={cn("flex h-9 items-center gap-2 px-3 text-xs", className)}>
      <svg aria-hidden viewBox="0 0 12 12" className="size-3 fill-current">
        <path d={isMoving ? "M2 1h3v10H2zM7 1h3v10H7z" : "M2 1l9 5-9 5z"} />
      </svg>
      {isMoving ? common.pauseMotion : common.playMotion}
    </button>
  );
}
