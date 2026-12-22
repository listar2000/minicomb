// The part of the `pi` harness that runs inside Pi, as an extension. `pi.py` starts Pi with it.
//
// It lets Pi's own tools work in the sandbox: it asks `pi.py` to run a command there, and gets the answer, through the
// dialogs that Pi passes on to the program that started it. It also sends each request to the model as the agent's
// settings say, and reports what the request spent.
import { readFile } from "node:fs/promises";
import { posix } from "node:path";
import { isRetryableAssistantError, type Model } from "@earendil-works/pi-ai";
import { openAICompletionsApi } from "@earendil-works/pi-ai/compat";
import {
    type BashOperations,
    createBashToolDefinition,
    createEditToolDefinition,
    createReadToolDefinition,
    createWriteToolDefinition,
    type ExtensionAPI,
    type ExtensionUIContext,
    type ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import type { TSchema } from "typebox";

const { url, model, options, system, workspace } = JSON.parse(process.env.MINICOMB_AGENT!);

// Pi puts this in place of a `~` in a path. In a sandbox, commands run as root.
process.env.HOME = "/root";

const LONGEST_FILE = 10_000_000;

export default function (pi: ExtensionAPI) {
    let ui: ExtensionUIContext;
    pi.on("session_start", (_event, context) => {
        ui = context.ui;
    });

    async function run(command: string, { stdin, timeout }: { stdin?: string; timeout?: number } = {}) {
        if (/[\0\ud800-\udfff]/u.test(command)) {
            throw new Error("Nothing was run. Bash cannot get a NUL character or half of a surrogate pair.");
        }
        const answer = await ui.input("exec", JSON.stringify({ command, stdin, timeout }));
        if (answer === undefined) throw new Error("aborted"); // Pi's word for a command that was stopped.
        return JSON.parse(answer) as { exit_code: number; stdout: string; stderr: string };
    }

    async function succeed(command: string, stdin?: string) {
        const { exit_code, stdout, stderr } = await run(command, { stdin });
        if (exit_code !== 0) throw new Error(stderr.trim() || `exit code ${exit_code}`);
        return stdout;
    }

    const files = {
        async access(path: string) {
            const { exit_code } = await run(`test -e ${quoted(path)}`);
            // After this code, Pi also looks for the name in other spellings.
            if (exit_code !== 0) throw Object.assign(new Error(`there is no ${path}`), { code: "ENOENT" });
        },
        async readFile(path: string) {
            // As base64, so that the bytes stay what they are.
            const start = await succeed(`set -o pipefail; head -c ${LONGEST_FILE + 1} < ${quoted(path)} | base64`);
            const bytes = Buffer.from(start, "base64");
            if (bytes.length <= LONGEST_FILE) return bytes;
            throw new Error(`${path} is longer than ${LONGEST_FILE} bytes. Use bash to look at it or change it.`);
        },
        async writeFile(path: string, content: string) {
            await succeed(`cat > ${quoted(path)}`, content.toWellFormed());
        },
        async mkdir(path: string) {
            await succeed(`mkdir -p ${quoted(path)}`);
        },
        // Not every model takes images. Pi tells the model that it left one out, where it would get the bytes as text.
        detectImageMimeType: async (path: string) => (/\.(png|jpe?g|gif|webp|bmp)$/i.test(path) ? "image/png" : null),
    };

    const commands: BashOperations = {
        async exec(command, _folder, { onData, timeout }) {
            // Errors come where they happened, except what bash says about a mistake in the first line.
            const { exit_code, stdout, stderr } = await run(`exec 2>&1; ${command}`, { timeout });
            onData(Buffer.from(stdout + stderr + (exit_code === 124 ? "\n(it ran out of time)" : "")));
            return { exitCode: exit_code };
        },
    };

    function register<P extends TSchema, D, S>(tool: ToolDefinition<P, D, S>) {
        pi.registerTool({
            ...tool,
            // A command may be there to look at the edit before it.
            executionMode: "sequential",
            // Without the context, because its working folder is one on this machine.
            execute: (id, input, signal, update) => tool.execute(id, input, signal, update, undefined!),
        });
    }

    register(createReadToolDefinition(workspace, { operations: files }));
    register(createEditToolDefinition(workspace, { operations: files }));
    register(createWriteToolDefinition(workspace, { operations: files }));
    const bash = createBashToolDefinition(workspace, { operations: commands, exposeSessionEnvironment: false });
    // Pi's own text says that there is no default. The system prompt says what it is.
    Object.assign(bash.parameters.properties.timeout, { description: "Timeout in seconds (optional)" });
    register({
        ...bash,
        async execute(...call) {
            const result = await bash.execute(...call);
            // The model gets the end of a long output, and the path of a file with all of it, which is on this machine.
            const path = result.details?.fullOutputPath;
            if (path) {
                await files.mkdir(posix.dirname(path));
                await files.writeFile(path, await readFile(path, "utf8"));
            }
            return result;
        },
    });

    pi.on("before_agent_start", ({ systemPromptOptions: prompt }) => {
        // Pi's own prompt is about this machine. What its tools say about their use holds in the sandbox too.
        const rules = prompt.selectedTools.flatMap((tool) => prompt.toolGuidelines[tool] ?? []);
        prompt.customPrompt = [system, ...rules.map((rule) => `- ${rule}`)].join("\n");
        prompt.sections.cwd = workspace;
    });

    pi.registerProvider("minicomb", {
        baseUrl: url,
        apiKey: "$MINICOMB_KEY",
        api: "openai-completions",
        models: [
            {
                id: model,
                name: model,
                reasoning: true,
                input: ["text"],
                cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
                // Nobody told us the limits of the model. With these, Pi sums up a conversation when the service says
                // that it is too long, never before, and never because an answer was cut off.
                contextWindow: Number.MAX_SAFE_INTEGER,
                maxTokens: 1,
                // Anthropic caches only what a request marks. Other services may refuse the marks.
                compat: model.startsWith("anthropic/") ? { cacheControlFormat: "anthropic" } : {},
            },
        ],
        // Every request goes through here, also one for a summary.
        streamSimple(used, context, given) {
            let usage: object | undefined;
            let status = 0;
            let comeBack = false;
            const answer = openAICompletionsApi().streamSimple(used as Model<"openai-completions">, context, {
                ...given,
                onPayload(payload) {
                    // Pi would add an output limit, and for some services a setting that turns reasoning off.
                    const { model, messages, tools, stream, stream_options } = payload as Record<string, unknown>;
                    return { model, messages, tools, stream, stream_options, ...options };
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
                ui.setStatus("request", JSON.stringify({ usage, may_pass }));
            });
            return answer;
        },
    });
}

function quoted(path: string) {
    return `'${path.replaceAll("'", `'\\''`)}'`;
}
