import { cva, type VariantProps } from "class-variance-authority";
import * as React from "react";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium uppercase tracking-wider",
  {
    variants: {
      variant: {
        neutral: "border-slate-700 bg-slate-800/80 text-slate-300",
        emerald: "border-emerald-500/30 bg-emerald-500/15 text-emerald-300",
        rose: "border-rose-500/30 bg-rose-500/15 text-rose-300",
        amber: "border-amber-500/35 bg-amber-500/15 text-amber-300",
        sky: "border-sky-500/30 bg-sky-500/15 text-sky-300",
      },
    },
    defaultVariants: {
      variant: "neutral",
    },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
