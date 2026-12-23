const isPages = process.env.GITHUB_PAGES === "true";
const basePath = isPages ? (process.env.PAGES_BASE_PATH || "") : "";

/** @type {import('next').NextConfig} */
const nextConfig = {
  ...(isPages ? { output: "export" } : {}),
  basePath,
  assetPrefix: basePath || undefined,
  images: { unoptimized: true },
};

export default nextConfig;
