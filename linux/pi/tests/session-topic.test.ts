import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import extension, { toTopic } from "../extensions/session-topic.ts";

beforeEach(() => {
	process.env.HERDR_ENV = "1";
	process.env.HERDR_PANE_ID = "w1:p1";
});

type Options = { name?: string; userMessages?: string[]; mode?: string; complete?: () => Promise<unknown> };

function setup({ name, userMessages = [], mode = "tui", complete }: Options = {}) {
	const handlers = new Map<string, (event: unknown, ctx: unknown) => unknown>();
	const reports: string[][] = [];
	const state = { name, modelCalls: 0 };
	const pi = {
		on: (event: string, handler: (event: unknown, ctx: unknown) => unknown) => handlers.set(event, handler),
		getSessionName: () => state.name,
		setSessionName: (value: string) => {
			state.name = value;
			// Pi emits this event itself, without awaiting the handlers.
			void handlers.get("session_info_changed")?.({ type: "session_info_changed", name: value }, ctx);
		},
		exec: async (_command: string, args: string[]) => {
			reports.push(args);
		},
	};
	const ctx = {
		mode,
		model: { id: "fake" },
		modelRegistry: {
			complete: async () => {
				state.modelCalls++;
				if (complete) return complete();
				return { stopReason: "stop", content: [{ type: "text", text: "Model topic" }] };
			},
		},
		sessionManager: {
			getBranch: () => userMessages.map((content) => ({ type: "message", message: { role: "user", content } })),
		},
	};
	extension(pi as never);
	const emit = async (type: string, event: object = {}) => {
		await handlers.get(type)?.({ type, ...event }, ctx);
		await new Promise((resolve) => setImmediate(resolve));
	};
	return { emit, reports, state };
}

const userTurn = (prompt: string) => ({ messageType: "user", prompt });

test("toTopic keeps one clean line", () => {
	assert.equal(toTopic('  "Fix the\n login bug." '), "Fix the login bug");
	assert.equal(toTopic("[Image #1] what is this"), "what is this");
	assert.equal(toTopic("[Image #1]"), "");
});

test("toTopic cuts at a word boundary within the limit", () => {
	assert.equal(toTopic("one two three four five six seven eight nine ten"), "one two three four five six seven…");
	assert.equal(toTopic("a".repeat(60)), `${"a".repeat(39)}…`);
});

test("toTopic never splits an emoji", () => {
	for (const pad of [37, 38, 39, 40]) assert.ok(toTopic(`${"a".repeat(pad)}😀😀😀`).isWellFormed());
});

test("names a new chat from the submitted prompt", async () => {
	const { emit, state } = setup();
	await emit("before_agent_start", userTurn("fix the login bug"));
	assert.equal(state.name, "Model topic");
});

test("names an unnamed resumed session at start", async () => {
	const { emit, state } = setup({ userMessages: ["[Image #1]", "fix the login bug"] });
	await emit("session_start");
	assert.equal(state.name, "Model topic");
});

test("falls back to the message when the model call fails", async () => {
	const failures = [async () => Promise.reject(new Error("offline")), async () => ({ stopReason: "error", content: [] })];
	for (const complete of failures) {
		const { emit, state } = setup({ complete });
		await emit("before_agent_start", userTurn("fix the login bug"));
		assert.equal(state.name, "fix the login bug");
	}
});

test("never replaces an existing name", async () => {
	const { emit, state } = setup({ name: "Manual" });
	await emit("before_agent_start", userTurn("fix the login bug"));
	assert.equal(state.name, "Manual");
	assert.equal(state.modelCalls, 0);
});

test("keeps a name set while the model was answering", async () => {
	const { emit, state } = setup({
		complete: async () => {
			state.name = "Manual";
			return { stopReason: "stop", content: [{ type: "text", text: "Model topic" }] };
		},
	});
	await emit("before_agent_start", userTurn("fix the login bug"));
	assert.equal(state.name, "Manual");
});

test("reports an automatic name to herdr", async () => {
	const { emit, reports } = setup();
	await emit("before_agent_start", userTurn("fix the login bug"));
	assert.deepEqual(reports, [
		["pane", "report-metadata", "w1:p1", "--source", "user:session-topic", "--title", "Model topic"],
	]);
});

test("drops a naming request while another is in flight", async () => {
	const answer = Promise.withResolvers<unknown>();
	const { emit, state } = setup({ complete: () => answer.promise });
	await emit("before_agent_start", userTurn("fix the login bug"));
	await emit("before_agent_start", userTurn("something else"));
	assert.equal(state.modelCalls, 1);
	answer.resolve({ stopReason: "stop", content: [{ type: "text", text: "Model topic" }] });
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(state.name, "Model topic");
	assert.equal(state.modelCalls, 1);
});

test("ignores a run started by a custom message", async () => {
	const { emit, state } = setup();
	await emit("before_agent_start", { messageType: "custom", message: {} });
	assert.equal(state.name, undefined);
	assert.equal(state.modelCalls, 0);
});

test("reports, updates and clears the herdr title", async () => {
	const { emit, reports } = setup({ name: "First" });
	await emit("session_start");
	await emit("session_info_changed", { name: "Second" });
	await emit("session_shutdown");
	const base = ["pane", "report-metadata", "w1:p1", "--source", "user:session-topic"];
	assert.deepEqual(reports, [
		[...base, "--title", "First"],
		[...base, "--title", "Second"],
		[...base, "--clear-title"],
	]);
});

test("does nothing in headless modes", async () => {
	const { emit, reports, state } = setup({ mode: "json", userMessages: ["fix the login bug"] });
	await emit("session_start");
	await emit("before_agent_start", userTurn("fix the login bug"));
	await emit("session_info_changed", { name: "Named" });
	await emit("session_shutdown");
	assert.equal(state.name, undefined);
	assert.deepEqual(reports, []);
});

test("does not report outside herdr", async () => {
	delete process.env.HERDR_ENV;
	const { emit, reports } = setup({ name: "First" });
	await emit("session_start");
	assert.deepEqual(reports, []);
});
