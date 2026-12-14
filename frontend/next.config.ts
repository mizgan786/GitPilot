import type { NextConfig } from "next";

// URL of the FastAPI backend. Override with BACKEND_URL (frontend/.env.local).
// NOTE: rewrites are resolved when Next starts/builds, so set it before `next build`.
const BACKEND_URL = (process.env.BACKEND_URL || "http://localhost:8000").replace(
  /\/+$/,
  "",
);

const nextConfig: NextConfig = {
  // Gzip would buffer the Server-Sent Events stream that the chat uses for
  // token-by-token answers when it is proxied through the rewrites below.
  compress: false,
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${BACKEND_URL}/api/:path*`,
      },
      {
        source: "/oauth2/:path*",
        destination: `${BACKEND_URL}/oauth2/:path*`,
      },
      {
        source: "/login/:path*",
        destination: `${BACKEND_URL}/login/:path*`,
      },
    ];
  },
};

export default nextConfig;
