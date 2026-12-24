import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",
    include: ["tests/**/*.test.ts"],
    testTimeout: 15000,
    hookTimeout: 15000,
    // The real-backend integration test is gated by env vars and lives outside tests/.
    exclude: ["tests/integration/**", "node_modules/**", "dist/**"],
  },
});
