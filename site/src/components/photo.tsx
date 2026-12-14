import { useLocale } from "@/hooks/use-locale.ts";
import { filesOf, MEDIA, type MediaFile, type MediaName } from "@/content/media.ts";
import { cn } from "@/lib/utils";

type PhotoProps = { name: MediaName; sizes: string; isFirstScreen?: boolean; className?: string };

const sourceSet = (files: MediaFile[]): string => files.map(({ url, width }) => `${url} ${width}w`).join(", ");

/** An approved photograph in the best size and format, or a placeholder of the same shape. */
export function Photo({ name, sizes, isFirstScreen = false, className }: PhotoProps) {
  const { width, height } = MEDIA[name];
  const alt = useLocale().images[name];
  const avif = filesOf(name, "avif");
  const webp = filesOf(name, "webp");
  const fallback = webp.at(1) ?? webp.at(0);
  const shape = cn("block w-full object-cover", width / height > 1.6 ? "aspect-video" : "aspect-3/2", className);

  if (!fallback) return <div aria-hidden data-placeholder={name} className={cn("light-study", shape)} />;
  return (
    <picture>
      <source type="image/avif" srcSet={sourceSet(avif)} sizes={sizes} />
      <source type="image/webp" srcSet={sourceSet(webp)} sizes={sizes} />
      <img src={fallback.url} alt={alt} width={width * 100} height={height * 100} loading={isFirstScreen ? "eager" : "lazy"} fetchPriority={isFirstScreen ? "high" : "auto"} decoding="async" className={shape} />
    </picture>
  );
}
