import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, lstatSync, mkdtempSync, readdirSync, readlinkSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";

const linuxDir = realpathSync(resolve(import.meta.dirname, ".."));
const script = join(linuxDir, "install.sh");
const source = join(linuxDir, "pi/extensions/session-topic.ts");

function run(home: string, ...args: string[]): string {
	return execFileSync(script, [...args, "--home", home], { encoding: "utf8" });
}

test("dry-run writes nothing and lists the session-topic link", () => {
	const home = mkdtempSync(join(tmpdir(), "mw-install-dry-"));
	try {
		const dest = join(home, ".pi/agent/extensions/session-topic.ts");
		const output = run(home, "--dry-run");
		assert.ok(output.includes(`ln -s ${source} ${dest}`), output);
		assert.equal(existsSync(join(home, ".pi")), false);
	} finally {
		rmSync(home, { recursive: true, force: true });
	}
});

test("real run creates the session-topic link and a second run reports ok without a backup", () => {
	const home = mkdtempSync(join(tmpdir(), "mw-install-home-"));
	try {
		const dest = join(home, ".pi/agent/extensions/session-topic.ts");
		run(home);
		assert.ok(lstatSync(dest).isSymbolicLink());
		assert.equal(readlinkSync(dest), source);

		const second = run(home);
		assert.ok(second.includes(`ok  ${dest} -> ${source}`), second);
		assert.deepEqual(readdirSync(join(home, ".pi/agent/extensions")), ["session-topic.ts"]);
	} finally {
		rmSync(home, { recursive: true, force: true });
	}
});
