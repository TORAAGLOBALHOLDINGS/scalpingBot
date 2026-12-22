"use client";

import React from "react";
import { AIProviderSettingsPanel } from "@/components/studio/ai-provider-settings-panel";
import { Badge } from "@/components/ui/badge";

export default function AIProviderSettingsPage() {
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold tracking-tight text-white">AI Provider Settings</h1>
            <Badge variant="sky">OpenAI & Google Gemini</Badge>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Configure per-user envelope-encrypted LLM API keys, discover available models, test
            connectivity, and enforce daily/monthly USD API spending caps.
          </p>
        </div>
      </div>

      <AIProviderSettingsPanel />
    </div>
  );
}
