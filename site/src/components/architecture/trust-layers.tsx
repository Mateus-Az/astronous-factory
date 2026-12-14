import { useState } from "react";
import { TRUST_LAYERS, type TrustLayer } from "@/content/decisions.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { cn } from "@/lib/utils";

/** Where each plate sits in the stack and how far it rises when it is the one being read. Literal, for the stylesheet to find them. */
const PLATES: Record<TrustLayer, string> = {
  person: "inset-0 translate-z-0 data-[lit=true]:translate-z-6 data-[lit=true]:border-person data-[lit=true]:bg-orange/12",
  coordinator: "inset-[11%] translate-z-10 data-[lit=true]:translate-z-18",
  worker: "inset-[22%] translate-z-20 data-[lit=true]:translate-z-28",
  agent: "inset-[33%] translate-z-30 data-[lit=true]:translate-z-40 data-[lit=true]:border-fg data-[lit=true]:bg-fg/8",
};

const numberOf = (layer: TrustLayer): string => String(TRUST_LAYERS.indexOf(layer) + 1).padStart(2, "0");

/** Four plates one over the other, seen from above and from the side: each layer rests on the one that answers for it. */
function Plates({ lit }: { lit: TrustLayer }) {
  return (
    <div aria-hidden className="mx-auto aspect-[5/4] w-full max-w-[34rem] perspective-[1600px]">
      <div className="relative mx-auto mt-[6%] aspect-square w-[68%] rotate-x-[56deg] rotate-z-[-40deg] transform-3d">
        {TRUST_LAYERS.toReversed().map((layer) => (
          <div
            key={layer}
            data-lit={layer === lit}
            className={cn("absolute rounded-[12%] border border-fg/35 bg-panel shadow-float transition-[translate,background-color,border-color] duration-500 transform-3d before:absolute before:-inset-px before:-translate-z-2 before:rounded-[inherit] before:border before:border-fg/25 before:bg-wash data-[lit=true]:border-machine data-[lit=true]:bg-cyan/14", PLATES[layer])}
          >
            <span className="absolute start-[7%] top-[5%] font-mono text-xs text-fg-soft">{numberOf(layer)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * The layers of trust as a stack of plates and as a list. The list is the content; the plates only show which layer is being read,
 * so the chapter is complete with no script.
 */
export function TrustLayers() {
  const { trust } = useArchitectureText();
  const [open, setOpen] = useState<TrustLayer>(TRUST_LAYERS[0]);
  const [hovered, setHovered] = useState<TrustLayer>();
  return (
    <div className="grid items-center gap-x-16 gap-y-10 lg:grid-cols-2">
      <Plates lit={hovered ?? open} />
      <ol className="border-t border-line-strong" onPointerLeave={() => setHovered(undefined)}>
        {TRUST_LAYERS.map((layer) => (
          <li key={layer} className="border-b border-line">
            <details name="trust-layer" open={layer === open} onToggle={(event) => { if (event.currentTarget.open) setOpen(layer); }} onPointerEnter={() => setHovered(layer)} className="group">
              <summary className="flex min-h-16 list-none items-center gap-4 py-4 [&::-webkit-details-marker]:hidden">
                <span className="w-6 font-mono text-xs text-mute">{numberOf(layer)}</span>
                <span className="font-display text-xl tracking-[-0.02em] md:text-2xl">{trust.layers[layer].name}</span>
                <svg aria-hidden viewBox="0 0 10 10" className="ms-auto size-3 shrink-0 fill-none stroke-current text-mute transition-transform duration-200 group-open:rotate-180"><path d="M2 3.5l3 3 3-3" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
              </summary>
              <dl className="grid gap-x-8 gap-y-4 ps-10 pb-6 text-[0.9375rem] leading-relaxed sm:grid-cols-2">
                <div><dt className="label-caps text-mute">{trust.can}</dt><dd className="mt-2 text-fg">{trust.layers[layer].can}</dd></div>
                <div><dt className="label-caps text-mute">{trust.never}</dt><dd className="mt-2 text-fg-soft">{trust.layers[layer].never}</dd></div>
              </dl>
            </details>
          </li>
        ))}
      </ol>
    </div>
  );
}
