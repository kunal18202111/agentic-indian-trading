/** @type {import('next').NextConfig} */
// `standalone` (minimal server for the Docker image) is switched on only by the Dockerfile; local `next start` / `next dev` are unaffected.
const nextConfig = { reactStrictMode: true, ...(process.env.NEXT_STANDALONE === "1" ? { output: "standalone" } : {}) };
export default nextConfig;
