import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

const badgeVariants = cva("inline-flex h-6 shrink-0 items-center rounded-full border px-2.5 text-xs leading-none whitespace-nowrap", {
  variants: {
    variant: {
      code: "border-machine/40 text-machine",
      agent: "border-fg/30 text-fg",
      person: "border-person/50 text-person",
      outline: "border-line-strong text-fg-soft",
    },
  },
  defaultVariants: { variant: "outline" },
});

export function Badge({ className, variant, ...props }: ComponentProps<"span"> & VariantProps<typeof badgeVariants>) {
  return <span data-slot="badge" className={cn(badgeVariants({ variant }), className)} {...props} />;
}
