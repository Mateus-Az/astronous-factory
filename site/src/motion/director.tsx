/**
 * Everything that moves with the scroll. The only file that knows GSAP and Lenis: the sections mark what may move with data
 * attributes, and without this file the page is complete and still.
 */
import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { SplitText } from "gsap/SplitText";
import Lenis from "lenis";
import "lenis/dist/lenis.css";
import { BEAT_EVENT } from "@/motion/beat-event.ts";

gsap.registerPlugin(useGSAP, ScrollTrigger, SplitText);

const MOVING = "(prefers-reduced-motion: no-preference)";
/** A screen wide and tall enough to hold a scene in place. Smaller ones scroll through the scenes as usual. */
const STAGED = `${MOVING} and (min-width: 64rem) and (min-height: 40rem)`;
/** Screens of scroll that each stage of the path holds the page for. */
const BEAT_SCROLL = 0.85;
/** The passage between two scenes, in beats: the line crosses the screen, then opens into the next photograph. */
const PASSAGE = { sweep: 0.12, lead: 0.14, spread: 0.22 };

let lenis: Lenis | undefined;

function smoothScroll() {
  const scroll = new Lenis({ anchors: true });
  const tick = (seconds: number) => scroll.raf(seconds * 1000);
  lenis = scroll;
  scroll.on("scroll", ScrollTrigger.update);
  gsap.ticker.add(tick);
  gsap.ticker.lagSmoothing(0);
  return () => {
    gsap.ticker.remove(tick);
    scroll.destroy();
    lenis = undefined;
  };
}

/**
 * "Home" is the top of the page, so its address stays clean enough to copy. The opening is held on the screen while the page
 * covers it, so a jump to the element itself would stop where it is held.
 */
function homeIsTheTop() {
  const goToTop = () => {
    if (location.hash !== "#home") return;
    history.replaceState(history.state, "", location.pathname + location.search);
    if (lenis) lenis.scrollTo(0);
    else scrollTo({ top: 0 });
  };
  goToTop();
  addEventListener("hashchange", goToTop);
  return () => removeEventListener("hashchange", goToTop);
}

/** Lines rise from behind a mask, and the mask is removed when they arrive: at rest the title is plain text again. */
function revealTitles() {
  for (const title of gsap.utils.toArray<HTMLElement>("[data-reveal]")) {
    SplitText.create(title, {
      type: "lines",
      mask: "lines",
      linesClass: "reveal-line",
      autoSplit: true,
      onSplit: (split) => gsap.from(split.lines, {
        yPercent: 125,
        duration: 0.9,
        ease: "power4.out",
        stagger: 0.08,
        scrollTrigger: { trigger: title, start: "top 88%", once: true },
        onComplete: () => { split.revert(); },
      }),
    });
  }
}

function raiseCards() {
  ScrollTrigger.batch("[data-rise]", {
    start: "top 90%",
    once: true,
    onEnter: (cards) => gsap.from(cards, { y: 28, autoAlpha: 0, duration: 0.8, ease: "power3.out", stagger: 0.08, overwrite: true }),
  });
}

type SlitLight = { line: Element | null; top: Element | null; bottom: Element | null };

/** The line of light crosses the screen at half height, then opens: cyan edge upwards, orange edge downwards, the scene between them. */
function openScene(timeline: gsap.core.Timeline, scene: HTMLElement, { line, top, bottom }: SlitLight, at: number) {
  const { sweep, spread } = PASSAGE;
  const opening = { duration: spread, ease: "power2.inOut" };
  timeline
    .set(line, { autoAlpha: 1 }, at - sweep)
    .fromTo(line, { scaleX: 0 }, { scaleX: 1, duration: sweep, ease: "power2.in" }, at - sweep)
    .set(line, { autoAlpha: 0 }, at)
    .set([top, bottom], { autoAlpha: 1 }, at)
    .fromTo(scene, { clipPath: "inset(50% 0% 50% 0%)" }, { clipPath: "inset(0% 0% 0% 0%)", ...opening }, at)
    .fromTo(top, { top: "50%" }, { top: "0%", ...opening }, at)
    .fromTo(bottom, { top: "50%" }, { top: "100%", ...opening }, at)
    .set([top, bottom], { autoAlpha: 0 }, at + spread);
}

/**
 * Holds the scenes in place while the scroll plays them: one beat of time per stage. Each photograph comes closer through its
 * whole stay, and its text arrives after the photograph has opened.
 */
function stageScenes() {
  const container = document.querySelector<HTMLElement>("[data-scenes]");
  if (!container) return;
  container.setAttribute("data-pinned", "");
  const scenes = gsap.utils.toArray<HTMLElement>("[data-scene]", container);
  const beats = gsap.utils.toArray<HTMLElement>("[data-beat]", container);
  const light = { line: container.querySelector("[data-slit-line]"), top: container.querySelector('[data-slit-edge="top"]'), bottom: container.querySelector('[data-slit-edge="bottom"]') };

  let announced = -1;
  const announce = (progress: number) => {
    const index = Math.min(beats.length - 1, Math.floor(progress * beats.length));
    if (index === announced) return;
    announced = index;
    container.dispatchEvent(new CustomEvent(BEAT_EVENT, { detail: beats[index].dataset.beat }));
  };

  const timeline = gsap.timeline({
    defaults: { ease: "none" },
    scrollTrigger: {
      trigger: container,
      start: "top top",
      end: () => `+=${Math.round(innerHeight * BEAT_SCROLL * beats.length)}`,
      pin: true,
      scrub: 0.6,
      anticipatePin: 1,
      invalidateOnRefresh: true,
      onUpdate: ({ progress }) => announce(progress),
    },
  });

  scenes.forEach((scene, index) => {
    const own = beats.filter((beat) => scene.contains(beat));
    const first = beats.indexOf(own[0]);
    const opens = index === 0 ? 0 : first - PASSAGE.lead;
    const covered = index === scenes.length - 1 ? beats.length : first + own.length - PASSAGE.lead + PASSAGE.spread;
    if (index > 0) openScene(timeline, scene, light, opens);
    timeline.fromTo(scene.querySelector("[data-scene-photo]"), { scale: 1.14 }, { scale: 1, duration: covered - opens }, opens);
  });
  beats.forEach((beat, index) => {
    if (index > 0) timeline.fromTo(beat, { autoAlpha: 0, y: 28 }, { autoAlpha: 1, y: 0, duration: 0.2, ease: "power2.out" }, index + 0.1);
    if (index < beats.length - 1) timeline.to(beat, { autoAlpha: 0, y: -20, duration: 0.14, ease: "power2.in" }, index + 0.68);
  });
  timeline.set({}, {}, beats.length);

  const jump = (event: MouseEvent) => {
    const link = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("[data-ruler] a") : null;
    const index = link ? beats.findIndex(({ id }) => `#${id}` === link.hash) : -1;
    const trigger = timeline.scrollTrigger;
    if (index < 0 || !trigger) return;
    // The stages share one place on the page here, so the address of a stage is a moment of the scroll, not an element.
    event.preventDefault();
    event.stopPropagation();
    const moment = trigger.start + ((index + 0.4) / beats.length) * (trigger.end - trigger.start);
    if (lenis) lenis.scrollTo(moment);
    else scrollTo({ top: moment });
  };
  container.addEventListener("click", jump);
  announce(0);
  ScrollTrigger.sort();

  return () => {
    container.removeEventListener("click", jump);
    container.removeAttribute("data-pinned");
  };
}

export default function MotionDirector() {
  useGSAP(() => {
    const restore = homeIsTheTop();
    const media = gsap.matchMedia();
    // The held scenes come first: they add height to the page, and everything below measures from it.
    media.add(STAGED, stageScenes);
    media.add(MOVING, () => {
      const stop = smoothScroll();
      revealTitles();
      raiseCards();
      return stop;
    });
    return restore;
  });
  return null;
}
