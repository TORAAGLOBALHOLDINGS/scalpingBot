"use client";

import React, { useMemo } from "react";
import { encodeQrMatrix } from "@/lib/qrcode";

interface QrCodeSvgProps {
  value: string;
  size?: number;
  label?: string;
}

export function QrCodeSvg({
  value,
  size = 168,
  label = "Authenticator TOTP QR Code",
}: QrCodeSvgProps) {
  const { viewSize, pathData } = useMemo(() => {
    const matrix = encodeQrMatrix(value);
    const quiet = 4;
    const n = matrix.length;
    const total = n + quiet * 2;
    const cmds: string[] = [];
    for (let y = 0; y < n; y++) {
      for (let x = 0; x < n; x++) {
        if (matrix[y][x]) {
          cmds.push(`M${x + quiet},${y + quiet}h1v1h-1z`);
        }
      }
    }
    return { viewSize: total, pathData: cmds.join("") };
  }, [value]);

  return (
    <svg
      data-testid="mfa-qr-svg"
      role="img"
      aria-label={label}
      width={size}
      height={size}
      viewBox={`0 0 ${viewSize} ${viewSize}`}
      shapeRendering="crispEdges"
      className="rounded-lg border border-border bg-white p-1"
    >
      <rect width={viewSize} height={viewSize} fill="#ffffff" />
      <path d={pathData} fill="#0f172a" />
    </svg>
  );
}
