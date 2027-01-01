import assert from "node:assert/strict";
import test from "node:test";
import { check, quick, docker } from "./check.mjs";

for (const full of [false, true]) {
  const name = full ? "check:full" : "check";
  const steps = full ? [...quick, ...docker] : quick;

  test(name + " runs in order and ends in green", async () => {
    const seen = [];
    const output = [];
    const code = await check(
      full,
      (step) => seen.push(step),
      (line) => output.push(line),
    );
    assert.deepEqual(seen, steps);
    assert.equal(code, 0);
    assert.equal(
      output.at(-1),
      "\n\x1b[32m✓ " + name + " passed — all checks succeeded\x1b[0m",
    );
  });

  test(name + " stops at each possible failure and ends in red", async () => {
    for (const [index, target] of steps.entries()) {
      const seen = [];
      const output = [];
      const code = await check(
        full,
        (step) => {
          seen.push(step);
          if (step === target) throw new Error("exit 7");
        },
        (line) => output.push(line),
      );
      assert.deepEqual(seen, steps.slice(0, index + 1));
      assert.equal(code, 1);
      assert.equal(
        output.at(-1),
        "\n\x1b[31m✗ " + name + " failed — " + target[0] + " (exit 7)\x1b[0m",
      );
    }
  });
}

test("full verification includes the same offline SEC import as CI", () => {
  const commands = docker.map(([, command]) => command);
  const imports = commands.filter((cmd) =>
    cmd.includes("scripts.verify_sec_html_import"),
  );
  assert.equal(imports.length, 1);
  assert.deepEqual(imports[0].slice(-2), [
    "scripts.verify_sec_html_import",
    "--offline",
  ]);
});

test("the time of each step and the total stand above the result", async () => {
  const output = [];
  let time = 0;
  const code = await check(
    false,
    (step) => {
      time += 65_000;
      if (step === quick[1]) throw new Error("exit 7");
    },
    (line) => output.push(line),
    () => time,
  );
  assert.equal(code, 1);
  assert.equal(
    output.at(-2),
    "\nTime for each step:\n" +
      "  1:05 min  Pre-commit configuration\n" +
      "  1:05 min  Pre-commit\n" +
      "  2:10 min  Total",
  );
});
