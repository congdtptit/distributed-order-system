/// <reference types="vitest/config" />
import dns from "node:dns";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Inside Docker, resolving a stopped service alias (e.g. `inventory`) falls through Docker's
// embedded DNS to upstream and blocks libuv threads for 4-8+ s per request. Use c-ares with a
// short timeout so healthy containers resolve in ~1-3 ms and stopped ones fail fast as 502.
const inDocker = fs.existsSync("/.dockerenv");
const dockerDns = new dns.Resolver({ timeout: 500, tries: 1 });

const fastLookup: http.AgentOptions["lookup"] = (hostname, options, callback) => {
  if (!inDocker || hostname === "localhost" || net.isIP(hostname) !== 0) {
    dns.lookup(hostname, options, callback);
    return;
  }
  dockerDns.resolve4(hostname, (err, addresses) => {
    if (err || !addresses.length) {
      const failure =
        err ?? Object.assign(new Error(`ENOTFOUND ${hostname}`), { code: "ENOTFOUND" });
      if (options.all) {
        (callback as (err: NodeJS.ErrnoException | null, addresses: dns.LookupAddress[]) => void)(
          failure,
          [],
        );
      } else {
        (callback as (err: NodeJS.ErrnoException | null, address: string, family: number) => void)(
          failure,
          "",
          4,
        );
      }
      return;
    }
    if (options.all) {
      (callback as (err: NodeJS.ErrnoException | null, addresses: dns.LookupAddress[]) => void)(
        null,
        addresses.map((address) => ({ address, family: 4 })),
      );
      return;
    }
    (callback as (err: NodeJS.ErrnoException | null, address: string, family: number) => void)(
      null,
      addresses[0] ?? "",
      4,
    );
  });
};

const proxyAgent = new http.Agent({ lookup: fastLookup });

// The screens call /api/<service>/...; the dev server forwards each prefix to its service
// (section 2 of docs/03-implementation-plan.md, "The screens decide nothing"). The service
// containers run in compose; a target can be overridden with API_<NAME>.
const services: Record<string, string> = {
  pos01: "http://pos01:8000",
  pos02: "http://pos02:8000",
  online: "http://online:8000",
  inventory: "http://inventory:8000",
  inv1: "http://inventory-1:8000",
  inv2: "http://inventory-2:8000",
  kitchen: "http://kitchen:8000",
  reports: "http://query:8000",
};

const proxy = Object.fromEntries(
  Object.entries(services).map(([name, target]) => {
    const resolvedTarget = process.env[`API_${name.toUpperCase()}`] ?? target;
    return [
      `/api/${name}`,
      {
        target: resolvedTarget,
        changeOrigin: true,
        proxyTimeout: 12_000,
        ...(resolvedTarget.startsWith("http://") ? { agent: proxyAgent } : {}),
        rewrite: (path: string) => path.slice(`/api/${name}`.length) || "/",
      },
    ];
  }),
);

export default defineConfig({
  plugins: [tailwindcss(), react()],
  server: { host: true, port: 5174, strictPort: true, watch: { usePolling: true }, proxy },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
