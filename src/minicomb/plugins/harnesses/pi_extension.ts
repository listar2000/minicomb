// The part of the `pi` harness that runs inside Pi, as an extension.
//
// It tells `pi.py` what happens: one JSON object on each line, on file descriptor 3. Pi's own `--mode json` would print
// a line for every few letters. The calls to the model are Pi's own.
import { writeSync } from "node:fs";
import { type AssistantMessage, isRetryableAssistantError } from "@earendil-works/pi-ai";
import {
    createBashToolDefinition,
    createEditToolDefinition,
    createWriteToolDefinition,
    type ExtensionAPI,
    type ExtensionContext,
    isToolCallEventType,
    type ToolDefinition,
} from "@earendil-works/pi-coding-agent";

const COMMAND_S = 10 * 60;

const { MODEL, MODEL_PROVIDER, MODEL_URL, MODEL_KEY_NAME, MODEL_OPTIONS } = process.env as Record<string, string>;
// Pi reads the key from these when it calls the model.
const KEYS = ["MODEL_KEY", MODEL_KEY_NAME];

function tell(event: object) {
    writeSync(3, `${JSON.stringify(event)}\n`);
}

// Pi knows a lost connection, but not a reply that a service in between ended in the middle of a line.
const may_pass = (message: AssistantMessage) =>
    isRetryableAssistantError(message) || !!message.errorMessage?.includes("malformed server-sent event");

export default function (pi: ExtensionAPI) {
    // Pi cuts off the white space around its input, so `pi.py` puts a character before and after the message.
    pi.on("input", ({ text }) => ({ action: "transform", text: text.slice(1, -1) }));

    pi.on("session_start", (_event, context) => {
        // For an ID that is not in its list, Pi takes any model whose ID contains it.
        if (context.model?.id !== MODEL) {
            console.error(`${MODEL_PROVIDER} has no model ${MODEL} in Pi's list; did you mean ${context.model?.id}?`);
            process.exit(1);
        }
        // Without this, Ctrl-C ends Pi at once, and the session lacks what the last command printed.
        process.on("SIGINT", () => context.abort());
    });

    // Pi takes the price of another model for one that is not in its list.
    const has_price = (context: ExtensionContext) =>
        context.model !== undefined && context.modelRegistry.find(context.model.provider, context.model.id) !== undefined;

    // OpenRouter chooses a company for each request, and they ask different prices. Pi's list has one for each model.
    const is_estimate = MODEL_PROVIDER === "openrouter";

    pi.on("tool_execution_start", tell);
    pi.on("message_end", ({ type, message }, context) => {
        if (message.role !== "assistant") return;
        tell({ type, message, has_price: has_price(context), is_estimate, may_pass: may_pass(message) });
    });
    pi.on("session_compact", ({ type, compactionEntry }, context) => {
        tell({ type, usage: compactionEntry.usage, has_price: has_price(context), is_estimate });
    });
    pi.on("session_compact_failed", ({ type, errorMessage }) => {
        const message = { stopReason: "error", errorMessage } as AssistantMessage;
        tell({ type, errorMessage, may_pass: may_pass(message) });
    });
    pi.on("agent_settled", tell);

    // They go into the session, and hold the diff of an edit. There, a key of several lines has a number in front of
    // each, so minicomb would not find it. The signatures of the reasoning have to stay, because the model gets them
    // back. They repeat it only as JSON, in which minicomb does find a key.
    pi.on("tool_result", () => ({ details: {} }));

    // Pi runs the tools of one reply at the same time, but a command may be there to look at the edit before it.
    const folder = process.cwd();
    const bash = createBashToolDefinition(folder, {
        // The agent's commands do not need the key, and `env` would print it.
        spawnHook: (command) => ({
            ...command,
            env: Object.fromEntries(Object.entries(command.env).filter(([name]) => !KEYS.includes(name))),
        }),
    });
    Object.assign(bash.parameters.properties.timeout, { description: `Timeout in seconds (default: ${COMMAND_S})` });
    const tools: ToolDefinition<any, any, any>[] = [
        bash,
        createEditToolDefinition(folder),
        createWriteToolDefinition(folder),
    ];
    for (const tool of tools) pi.registerTool({ ...tool, executionMode: "sequential" });

    // Pi has no limit of its own, so a command that hangs would take the rest of the reply.
    pi.on("tool_call", (event) => {
        if (isToolCallEventType("bash", event)) event.input.timeout ??= COMMAND_S;
    });

    // Each request says to which session it belongs. A service with several companies or accounts behind it can then
    // keep a session on one of them, whose cache has it, and spread the sessions, which often begin in the same way.
    // Pi itself says it only to OpenRouter.
    pi.on("before_provider_headers", ({ headers }, context) => {
        if (MODEL_PROVIDER !== "amazon-bedrock") headers["x-session-id"] ??= context.sessionManager.getSessionId();
    });

    if (MODEL_PROVIDER !== "minicomb") return;
    // Only an address, so Pi has to be told what is there.
    pi.registerProvider("minicomb", {
        baseUrl: MODEL_URL,
        apiKey: "$MODEL_KEY",
        api: "openai-completions",
        models: [
            {
                id: MODEL,
                name: MODEL,
                // Pi asks a model to think only if it can, and nobody told us. A service may refuse to be asked.
                reasoning: "defaultThinkingLevel" in JSON.parse(MODEL_OPTIONS),
                input: ["text"],
                cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
                // Nobody told us the limits either. With these, Pi sums up a session when the service says that
                // it is too long, never before, and never because an answer was cut off.
                contextWindow: Number.MAX_SAFE_INTEGER,
                maxTokens: 1,
                samplingParams: { max_tokens: undefined, max_completion_tokens: undefined }, // So `maxTokens` is not sent.
            },
        ],
    });
}
