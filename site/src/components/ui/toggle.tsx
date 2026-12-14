import * as TogglePrimitive from "@radix-ui/react-toggle";
import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

const toggleVariants = cva("inline-flex h-9 shrink-0 items-center gap-2 rounded-full border px-3.5 text-[0.8125rem] whitespace-nowrap transition-colors duration-200", {
  variants: {
    variant: {
      choice: "border-line-strong text-fg-soft hover:bg-wash hover:text-fg data-[state=on]:border-machine/60 data-[state=on]:bg-machine/12 data-[state=on]:text-machine",
      fault: "border-line-strong text-fg-soft before:size-2 before:rounded-full before:border before:border-mute hover:bg-wash hover:text-fg data-[state=on]:border-failed/60 data-[state=on]:bg-failed/12 data-[state=on]:text-fg data-[state=on]:before:border-failed data-[state=on]:before:bg-failed",
    },
  },
  defaultVariants: { variant: "choice" },
});

export function Toggle({ className, variant, ...props }: ComponentProps<typeof TogglePrimitive.Root> & VariantProps<typeof toggleVariants>) {
  return <TogglePrimitive.Root data-slot="toggle" className={cn(toggleVariants({ variant }), className)} {...props} />;
}
