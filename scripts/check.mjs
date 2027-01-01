import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const root = new URL("../", import.meta.url);
const backend = new URL("backend/", root);
const uv = ["uv", "run", "--project", "backend", "--locked", "pre-commit"];
const verify = (label, module, ...args) => [
  label,
  [
    "uv",
    "run",
    "--locked",
    "python",
    "-m",
    "scripts.verify_" + module,
    ...args,
  ],
  backend,
];

// The local hooks already run verify_backend, OpenAPI, format, lint and typecheck.
export const quick = [
  ["Pre-commit configuration", [...uv, "validate-config"]],
  [
    "Pre-commit",
    [...uv, "run", "--all-files", "--fail-fast", "--show-diff-on-failure"],
  ],
  ["Verification sequence", ["node", "--test", "scripts/check.test.mjs"]],
  ["Frontend tests", ["pnpm", "test"]],
  ["Frontend build", ["pnpm", "build"]],
];
export const docker = [
  ["Docker engine", ["docker", "info", "--format", "{{.ServerVersion}}"]],
  verify("PostgreSQL", "postgres"),
  verify("Backend images", "backend_images"),
  verify("Object storage", "object_storage"),
  verify("Parser isolation", "parser_isolation"),
  verify("OCR isolation", "ocr_isolation"),
  verify("Offline SEC HTML import", "sec_html_import", "--offline"),
  verify("Queue recovery", "queue_recovery"),
  verify("M0 runtime", "m0_runtime"),
  verify("M0 cleanup check", "runtime_cleanup"),
  verify("M1 runtime", "m1_runtime"),
  verify("M1 cleanup check", "runtime_cleanup"),
];

function execute([label, [command, ...args], cwd = root]) {
  return new Promise((resolve, reject) => {
    const hooks = label === "Pre-commit";
    const child = spawn(command, args, {
      cwd,
      stdio: hooks ? ["inherit", "pipe", "inherit"] : "inherit",
      env: { ...process.env, ...(hooks && { SKIP: "" }) },
    });
    let failure;
    let backendStep;
    let pending = "";
    child.stdout?.setEncoding("utf8").on("data", (chunk) => {
      process.stdout.write(chunk);
      const lines = (pending + chunk).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const hook = line.match(/^- hook id: (\S+)/);
        if (hook) failure = hook[1];
        if (failure === "backend-verification" && line.startsWith("==> ")) {
          backendStep = line.slice(4);
        }
      }
    });
    child.on("error", reject);
    child.on("close", (code, signal) => {
      if (code === 0) resolve();
      else
        reject(
          new Error(
            [backendStep || failure, signal || "exit " + code]
              .filter(Boolean)
              .join(", "),
          ),
        );
    });
  });
}

const minutes = (ms) => {
  const total = Math.round(ms / 1000);
  return (
    Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0") + " min"
  );
};

export async function check(
  full,
  run = execute,
  log = console.log,
  now = () => performance.now(),
) {
  const name = full ? "check:full" : "check";
  const steps = full ? [...quick, ...docker] : quick;
  const times = [];
  const begin = now();
  const summary = () =>
    log(
      "\nTime for each step:\n" +
        [...times, [now() - begin, "Total"]]
          .map(([ms, label]) => minutes(ms).padStart(10) + "  " + label)
          .join("\n"),
    );
  for (const [i, step] of steps.entries()) {
    const start = now();
    log("\n[" + (i + 1) + "/" + steps.length + "] " + step[0]);
    try {
      await run(step);
      times.push([now() - start, step[0]]);
    } catch (error) {
      times.push([now() - start, step[0]]);
      summary();
      log(
        "\n\x1b[31m✗ " +
          name +
          " failed — " +
          step[0] +
          " (" +
          error.message +
          ")\x1b[0m",
      );
      return 1;
    }
  }
  summary();
  log("\n\x1b[32m✓ " + name + " passed — all checks succeeded\x1b[0m");
  return 0;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  process.exitCode = await check(process.argv.includes("--full"));
}
