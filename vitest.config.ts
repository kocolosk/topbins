import { fileURLToPath } from "node:url";
import { cloudflareTest, readD1Migrations } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    projects: [
      {
        plugins: [
          cloudflareTest(async () => ({
            wrangler: { configPath: "./wrangler.jsonc" },
            miniflare: {
              bindings: {
                TEST_MIGRATIONS: await readD1Migrations(
                  fileURLToPath(new URL("./migrations", import.meta.url)),
                ),
              },
            },
          })),
        ],
        test: {
          name: "worker",
          include: ["test/worker.test.ts", "test/access.test.ts"],
        },
      },
      {
        test: {
          name: "node",
          environment: "node",
          include: [
            "test/pages.test.ts",
            "test/camera.test.ts",
            "test/preview.test.ts",
          ],
        },
      },
    ],
  },
});
