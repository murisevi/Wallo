import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // T3.8: Do not advertise framework via X-Powered-By header.
  poweredByHeader: false,
  // T3.2: Keep OAuth callback query parameters (?code=&state=) out of `next dev` logs.
  logging: {
    incomingRequests: {
      ignore: [/^\/(?:banking|connect|settings)\/callback(?:[/?#]|$)/],
    },
  },
  // Set by the production image: the server and only the files it uses.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  allowedDevOrigins: ["**.ts.net"],
  turbopack: {
    root: process.cwd(),
  },
};

export default nextConfig;
