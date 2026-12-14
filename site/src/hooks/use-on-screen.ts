import { useEffect, useState, type RefObject } from "react";

/** Whether the element is on screen and the browser tab is in front. Used to stop work nobody can see. */
export function useOnScreen(target: RefObject<Element | null>): boolean {
  const [isIntersecting, setIsIntersecting] = useState(false);
  const [isTabVisible, setIsTabVisible] = useState(true);

  useEffect(() => {
    if (!target.current) return;
    const observer = new IntersectionObserver(([entry]) => setIsIntersecting(entry.isIntersecting));
    observer.observe(target.current);
    return () => observer.disconnect();
  }, [target]);

  useEffect(() => {
    const update = () => setIsTabVisible(!document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  return isIntersecting && isTabVisible;
}
