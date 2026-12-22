// The part of the `pi` harness that runs inside Pi, as an extension.
//
// It sends each request to the model as the agent's settings say, and tells `pi.py` what happens: one JSON object on
// each line, on file descriptor 3. Pi's own `--mode json` would print a line for every few letters.
import { writeSync } from "node:fs";
import { isRetryableAssistantError, type Model } from "@earendil-works/pi-ai";
import { openAICompletionsApi } from "@earendil-works/pi-ai/compat";
import {
    createBashToolDefinition,
    createEditToolDefinition,
    createWriteToolDefinition,
    type ExtensionAPI,
    isToolCallEventType,
    type ToolDefinition,
} from "@earendil-works/pi-coding-agent";

const COMMAND_S = 10 * 60;

const { MODEL, MODEL_URL, MODEL_KEY, MODEL_OPTIONS } = process.env as Record<string, string>;
// The agent's commands inherit the variables that are left.
for (const name of ["MODEL", "MODEL_URL", "MODEL_KEY", "MODEL_OPTIONS"]) delete process.env[name];

function tell(event: object) {
    writeSync(3, `${JSON.stringify(event)}\n`);
}

export default function (pi: ExtensionAPI) {
    // Pi cuts off the white space around its input, so `pi.py` puts a character before and after the message.
    pi.on("input", ({ text }) => ({ action: "transform", text: text.slice(1, -1) }));

    pi.on("session_start", (_event, context) => {
        // Without this, Ctrl-C ends Pi at once, and the session lacks what the last command printed.
        process.on("SIGINT", () => context.abort());
    });

    pi.on("tool_execution_start", tell);
    pi.on("message_end", (event) => {
        if (event.message.role === "assistant") tell(event);
    });
    pi.on("session_compact_failed", tell);
    pi.on("agent_settled", tell);

    // They go into the session, and hold the diff of an edit. There, a key of several lines has a number in front of
    // each, so minicomb would not find it. The signatures of the reasoning have to stay, because the model gets them
    // back. They repeat it only as JSON, in which minicomb does find a key.
    pi.on("tool_result", () => ({ details: {} }));

    // Pi runs the tools of one reply at the same time, but a command may be there to look at the edit before it.
    const folder = process.cwd();
    const bash = createBashToolDefinition(folder);
    Object.assign(bash.parameters.properties.timeout, { description: `Timeout in seconds (default: ${COMMAND_S})` });
    const tools: ToolDefinition<any, any, any>[] = [
        bash,
        createEditToolDefinition(folder),
        createWriteToolDefinition(folder),
    ];
    for (const tool of tools) pi.registerTool({ ...tool, executionMode: "sequential" });

    // Pi has no limit of its own, so a command that hangs would take the rest of the turn.
    pi.on("tool_call", (event) => {
        if (isToolCallEventType("bash", event)) event.input.timeout ??= COMMAND_S;
    });

    pi.registerProvider("minicomb", {
        baseUrl: MODEL_URL,
        apiKey: "none", // The real one could have a `$`, which means something here.
        api: "openai-completions",
        models: [
            {
                id: MODEL,
                name: MODEL,
                reasoning: true,
                input: ["text"],
                cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
                // Nobody told us the limits of the model. With these, Pi sums up a conversation when the service says
                // that it is too long, never before, and never because an answer was cut off.
                contextWindow: Number.MAX_SAFE_INTEGER,
                maxTokens: 1,
                // Anthropic caches only what a request marks. Other services may refuse the marks.
                compat: MODEL.startsWith("anthropic/") ? { cacheControlFormat: "anthropic" } : {},
            },
        ],
        // Every request goes through here, also one for a summary.
        streamSimple(used, context, given) {
            let usage: object | undefined;
            let status = 0;
            let comeBack = false;
            const answer = openAICompletionsApi().streamSimple(used as Model<"openai-completions">, context, {
                ...given,
                apiKey: MODEL_KEY || "none",
                onPayload(payload) {
                    // Pi would add an output limit, and for some services a setting that turns reasoning off.
                    const { model, messages, tools, stream, stream_options } = payload as Record<string, unknown>;
                    return { model, messages, tools, stream, stream_options, ...JSON.parse(MODEL_OPTIONS) };
                },
                onResponse(response) {
                    status = response.status;
                    comeBack = "retry-after" in response.headers;
                    if (status < 400 && response.headers["content-type"]?.startsWith("text/html")) {
                        throw new Error("the service answered with a web page; is the url right?");
                    }
                },
                onProviderStreamEvent(chunk) {
                    usage = (chunk as { usage?: object }).usage ?? usage ?? {};
                },
            });
            // Without `usage`, the service refused the request. Without anything in it, the answer broke off.
            void answer.result().then((message) => {
                // Without a status, only the words of the error can tell.
                const may_pass =
                    status < 400
                        ? isRetryableAssistantError(message)
                        : comeBack || [408, 409, 429].includes(status) || status >= 500;
                tell({ type: "request", usage: usage ?? null, may_pass });
            });
            return answer;
        },
    });
}
