import { createContext, useContext, useEffect, useMemo, useState } from "react";

type Motion = { isMoving: boolean; toggle: () => void };

/** One switch for everything that moves on its own: the film, the scroll animations and the footer relief. */
export const MotionContext = createContext<Motion>({ isMoving: false, toggle: () => undefined });
export const useMotion = (): Motion => useContext(MotionContext);

/** Still on the server and for visitors who prefer reduced motion; they can still turn it on. */
export function useMotionState(): Motion {
  const [isMoving, setIsMoving] = useState(false);
  useEffect(() => setIsMoving(!matchMedia("(prefers-reduced-motion: reduce)").matches), []);
  return useMemo(() => ({ isMoving, toggle: () => setIsMoving((moving) => !moving) }), [isMoving]);
}
