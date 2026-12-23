/** @type {import('next').NextConfig} */
const isStaticExport = process.env.NEXT_STATIC_EXPORT === "true";

const nextConfig = {
  // Cloudflare Pages: NEXT_STATIC_EXPORT=true -> static `out/` build.
  // Docker/Cloud Run (default): standalone server build.
  output: isStaticExport ? "export" : "standalone",
  reactStrictMode: true,
  ...(isStaticExport ? { images: { unoptimized: true } } : {}),
};

module.exports = nextConfig;
