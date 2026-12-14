import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** A section title, one line per entry. The motion director reveals it line by line when it scrolls into view. */
export function SectionTitle({ lines, className }: { lines: readonly string[]; className?: string }) {
  return (
    <h2 data-reveal className={cn("font-display text-title text-fg", className)}>
      {lines.map((line) => <span key={line} className="block">{line} </span>)}
    </h2>
  );
}

/** A title with its lead beside it, on the grid every section shares. */
export function SectionHead({ lines, children }: { lines: readonly string[]; children?: ReactNode }) {
  return (
    <div className="grid gap-x-10 gap-y-6 lg:grid-cols-12 lg:items-end">
      <SectionTitle lines={lines} className="lg:col-span-7" />
      {children && <div className="lead-text grid gap-4 lg:col-span-5">{children}</div>}
    </div>
  );
}
