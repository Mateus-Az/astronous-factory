import { useEffect, useState } from "react";

/**
 * The element matching `selector` that covers a horizontal line of the screen: the last one, in page order, that starts above it.
 * Reads positions instead of using an IntersectionObserver because pinned and overlapping parts all intersect the same line.
 */
export function useElementAtLine(selector: string, lineOf: () => number): Element | undefined {
  const [element, setElement] = useState<Element>();

  useEffect(() => {
    const elements = [...document.querySelectorAll(selector)];
    let frame = 0;
    const update = () => {
      frame = 0;
      setElement(elements.findLast((candidate) => candidate.getBoundingClientRect().top <= lineOf()));
    };
    const schedule = () => { frame ||= requestAnimationFrame(update); };
    update();
    addEventListener("scroll", schedule, { passive: true });
    addEventListener("resize", schedule);
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener("scroll", schedule);
      removeEventListener("resize", schedule);
    };
  }, [selector, lineOf]);

  return element;
}
