import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-2 rounded-full font-medium whitespace-nowrap transition-[background-color,color,box-shadow] duration-200 aria-disabled:cursor-default aria-disabled:opacity-55",
  {
    variants: {
      variant: {
        primary: "bg-fg text-bg hover:bg-fg/85",
        secondary: "bg-panel/70 text-fg ring-1 ring-line-strong backdrop-blur-md ring-inset hover:ring-fg/50",
        person: "bg-orange text-[#1d0f03] hover:bg-orange/90",
      },
      size: { sm: "h-9 px-4 text-[0.8125rem]", md: "h-10 px-5 text-[0.8125rem]", lg: "h-12 px-6 text-sm" },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

type ButtonProps = ComponentProps<"button"> & VariantProps<typeof buttonVariants> & { asChild?: boolean };

export function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Element = asChild ? Slot : "button";
  return <Element data-slot="button" className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
