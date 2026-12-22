"use client";

import React from "react";
import {
  AIStrategyComparisonPanel,
  TradeJournalAndReviewPanel,
} from "@/components/studio/journal-and-comparison-panel";

export default function TradeJournalAndReviewsPage() {
  return (
    <div className="space-y-8">
      <TradeJournalAndReviewPanel />
      <AIStrategyComparisonPanel />
    </div>
  );
}
