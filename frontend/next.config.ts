import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  experimental: { cpus: 2 },
  // Block the independent compatibility session before the App Router shell.
  redirects() {
    return process.env.NEXT_PUBLIC_TEST_MODE === "mock" ? [] : [
      { source: "/legacy-library", destination: "/library", permanent: false },
    ];
  },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
