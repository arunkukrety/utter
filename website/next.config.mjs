/** @type {import('next').NextConfig} */
const nextConfig = {
  // Build to plain static files in out/ for Cloudflare (or any static host).
  output: "export",
  images: { unoptimized: true },
  trailingSlash: true,
};

export default nextConfig;
