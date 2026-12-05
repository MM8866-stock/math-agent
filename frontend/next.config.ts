import type { NextConfig } from "next";

import { buildApiRewriteDestination } from "./src/lib/api/runtime.server";

const allowedDevOrigins = [
  "127.0.0.1",
  "localhost",
  ...(process.env.NEXT_ALLOWED_DEV_ORIGINS ?? "")
    .split(",")
    .map((origin) => origin.trim())
    .filter(Boolean),
];

const nextConfig: NextConfig = {
  allowedDevOrigins,
  output: "standalone",
  async headers() {
    return [{
      source: "/:path*",
      headers: [{ key: "Content-Security-Policy", value: "frame-ancestors 'none'" }],
    }];
  },
  async rewrites() {
    // BACKEND_INTERNAL_URL 只在构建期 server 侧读取，浏览器 bundle 不含内部目标。
    return [
      {
        source: "/api/v1/:path*",
        destination: buildApiRewriteDestination(process.env.BACKEND_INTERNAL_URL),
      },
    ];
  },
};

export default nextConfig;
