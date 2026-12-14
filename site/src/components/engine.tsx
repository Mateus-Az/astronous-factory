import { SectionHead } from "@/components/section-title.tsx";
import { SimulationWindow } from "@/components/simulation-window.tsx";
import type { Factory } from "@/hooks/use-factory.ts";
import { useLocale } from "@/hooks/use-locale.ts";

export function Engine({ factory }: { factory: Factory }) {
  const { engine } = useLocale();
  return (
    <div className="section-y container-page">
      <SectionHead lines={engine.title}>{engine.lead}</SectionHead>
      <div className="mt-10 md:mt-14"><SimulationWindow factory={factory} /></div>
    </div>
  );
}
