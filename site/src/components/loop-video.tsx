/**
 * A silent loop over its poster. The poster is the first screen; the video is only requested after the page has loaded, and
 * never with reduced data. It stops off screen, in a hidden tab, and with the page's motion switch.
 */
import { useEffect, useRef, useState, type ComponentProps } from "react";
import { Photo } from "@/components/photo.tsx";
import { filesOf, MEDIA, type MediaFile, type MediaName } from "@/content/media.ts";
import { useMotion } from "@/hooks/use-motion.ts";
import { useOnScreen } from "@/hooks/use-on-screen.ts";
import { cn } from "@/lib/utils";

type NetworkInformation = { saveData?: boolean };

const savesData = (): boolean => Boolean((navigator as Navigator & { connection?: NetworkInformation }).connection?.saveData);

/** The smallest file that covers the box, or the largest one there is. */
function fittingFile(files: MediaFile[], boxWidth: number): MediaFile | undefined {
  const needed = boxWidth * Math.min(devicePixelRatio, 2);
  return files.find(({ width }) => width >= needed) ?? files.at(-1);
}

function usePageLoaded(): boolean {
  const [isLoaded, setIsLoaded] = useState(false);
  useEffect(() => {
    const finish = () => setIsLoaded(true);
    if (document.readyState === "complete") return finish();
    addEventListener("load", finish, { once: true });
    return () => removeEventListener("load", finish);
  }, []);
  return isLoaded;
}

type Source = MediaFile & { type: string };

type LoopVideoProps = ComponentProps<typeof Photo> & { name: MediaName; frameClassName?: string };

/** `className` shapes the picture and the film alike; `frameClassName` the box that holds them. */
export function LoopVideo({ className, frameClassName, ...photo }: LoopVideoProps) {
  const frame = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [hasStarted, setHasStarted] = useState(false);
  const isLoaded = usePageLoaded();
  const { isMoving } = useMotion();
  const shouldPlay = useOnScreen(frame) && isMoving && isLoaded;

  useEffect(() => {
    if (!shouldPlay || sources.length > 0 || savesData()) return;
    const { width: ratioWidth, height: ratioHeight } = MEDIA[photo.name];
    // A cropped film is drawn wider than its box, so the box height counts too.
    const width = frame.current ? Math.max(frame.current.clientWidth, (frame.current.clientHeight * ratioWidth) / ratioHeight) : innerWidth;
    const webm = fittingFile(filesOf(photo.name, "webm"), width);
    const mp4 = fittingFile(filesOf(photo.name, "mp4"), width);
    setSources([webm && { ...webm, type: "video/webm" }, mp4 && { ...mp4, type: "video/mp4" }].filter((file) => file !== undefined));
  }, [shouldPlay, sources.length, photo.name]);

  useEffect(() => {
    if (!shouldPlay) return video.current?.pause();
    // A browser may refuse to autoplay (battery saver, policy). The poster is then the right picture.
    video.current?.play().catch(() => undefined);
  }, [shouldPlay, sources]);

  return (
    <div ref={frame} className={cn("relative overflow-hidden", frameClassName)}>
      <Photo {...photo} className={className} />
      {sources.length > 0 && (
        <video ref={video} aria-hidden muted loop playsInline preload="auto" width={MEDIA[photo.name].width * 100} height={MEDIA[photo.name].height * 100} onPlaying={() => setHasStarted(true)} className={cn("absolute inset-0 size-full object-cover transition-opacity duration-700", className, !hasStarted && "opacity-0")}>
          {sources.map(({ url, type }) => <source key={type} src={url} type={type} />)}
        </video>
      )}
    </div>
  );
}
