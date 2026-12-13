import { cn } from "@/lib/utils";

/** An empty ring: this is not there yet. Orange stays reserved for people. */
export function PendingMark({ className }: { className?: string }) {
  return <span aria-hidden className={cn("inline-block size-2 shrink-0 rounded-full border border-current", className)} />;
}
