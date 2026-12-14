import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { LocaleContext, type Reading } from "@/hooks/use-locale.ts";
import { MotionContext, useMotionState } from "@/hooks/use-motion.ts";

/**
 * The scroll animations, loaded in the browser after the first screen is on it. The server never imports them, and until they
 * arrive the page is complete and still.
 */
function useMotionDirector(): ComponentType | undefined {
  const [Director, setDirector] = useState<ComponentType>();
  useEffect(() => {
    let isCurrent = true;
    void import("@/motion/director.tsx").then((module) => { if (isCurrent) setDirector(() => module.default); });
    return () => { isCurrent = false; };
  }, []);
  return Director;
}

/** What every page shares: the texts of the reader's language, the motion switch and the scroll animations. */
export function Site({ reading, children }: { reading: Reading; children: ReactNode }) {
  const motion = useMotionState();
  const MotionDirector = useMotionDirector();
  return (
    <LocaleContext value={reading}>
      <MotionContext value={motion}>
        <div data-motion={motion.isMoving ? "playing" : "paused"}>
          {children}
          {MotionDirector && <MotionDirector />}
        </div>
      </MotionContext>
    </LocaleContext>
  );
}
