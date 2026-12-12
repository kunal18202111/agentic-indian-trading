/** @type {import('next').NextConfig} */
// `standalone` makes `next build` emit a minimal server (only the files it needs) for the Docker image; it does not change `next dev`.
const nextConfig = { reactStrictMode: true, output: "standalone" };
export default nextConfig;
