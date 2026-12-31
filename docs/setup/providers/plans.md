# Subscription plans

How to run agents, LLMs and solvers on a plan such as ChatGPT or Claude, also when they work in the cloud.

Minicomb does not sign in to a plan. [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) does. It holds all your accounts, spreads the sessions over them, and answers at one address. For minicomb, that address is a [provider](README.md) like any other. You set it up once, and after that a run only names the model:

```toml
[agent.writer]
model = "plans:gpt-6.3-astra"

[llm.judge]
model = "vercel:google/gemini-4-neon"
```

We have used it with a ChatGPT plan, and with version 8.1.40.

## 1. Choose where it runs

An agent works in a [sandbox](../sandboxes/README.md), so the sandbox has to reach the proxy.

| Your sandboxes | Run the proxy on |
| --- | --- |
| [`sail`](../sandboxes/sail.md), [`modal`](../sandboxes/modal.md), or `docker` without Docker Desktop | A small machine at Sail, which gets a public HTTPS address |
| [`docker`](../sandboxes/docker.md) with Docker Desktop, or none | Your own machine |

For the first, make the machine and open a shell on it. It sleeps when nobody uses it, and wakes up in about a second when a request comes.

```sh
uvx sail auth login      # only if you have not used Sail here yet
uvx sail box create --app plans --name plans --visibility private
uvx sail box shell BOX   # BOX is the ID that the line before printed
```

`--visibility private` matters: without it, everybody in your organization at Sail can read the logins of your plans there.

## 2. Install and start it

This is for Linux on Intel or AMD. There are [others](https://github.com/router-for-me/CLIProxyAPI/releases/tag/v8.1.40).

```sh
mkdir -p ~/plans && cd ~/plans
curl -fsSL https://github.com/router-for-me/CLIProxyAPI/releases/download/v8.1.40/CLIProxyAPI_8.1.40_linux_amd64.tar.gz | tar -xz
cat > config.yaml << END
config-version: 8
server:
  host: "0.0.0.0"  # on your own machine, "127.0.0.1"
  port: 8317
access:
  api-keys: ["$(head -c 24 /dev/urandom | base64 | tr -d /+=)"]
routing:
  session-affinity: true
requests:
  nonstream-keepalive-interval: 15
  streaming:
    keepalive-seconds: 15
    send-keepalive-before-ft: true
END
nohup ./cli-proxy-api -config config.yaml > log.txt 2>&1 &
```

- **`api-keys`** has a new random key. Minicomb shows it to the proxy, and it has nothing to do with your plans. Whoever has it can use them up.
- **`session-affinity`** keeps each session on one account. Otherwise its next request may go to another one, which does not have the session in its cache.
- **`requests`** makes the proxy send signs of life while a model thinks, whether the answer comes bit by bit or all at once. Sail's address closes a connection that is silent for about six minutes.

## 3. Sign in to your plans

Sign in once for each account, in the same folder. For a second or a fifth account of the same kind, run the same line again and sign in as that one. The proxy notices each new account by itself.

| Plan | Command |
| --- | --- |
| ChatGPT | `./cli-proxy-api -codex-device-login` |
| Claude | `./cli-proxy-api -claude-login -no-browser` |
| Others | `./cli-proxy-api --help` lists them |

Both print an address to open in the browser of any machine. For ChatGPT, you type in a code there, which your account has to [allow first](https://developers.openai.com/codex/auth). For Claude, you end at a page that does not load: copy its address, and paste it when the command asks for it.

## 4. Give it an address

On your own machine it has two: `http://127.0.0.1:8317/v1` for LLMs, and `http://host.docker.internal:8317/v1` for agents in Docker. If you have both, do step 5 for each, with two names.

At Sail, run this on the machine that runs minicomb. It prints the address, which stays the same:

```sh
uvx sail box expose BOX 8317 --allowlist minicomb --allowlist harbor --allowlist "$(curl -s https://api.ipify.org)"
```

Only those on the list get through, and even they need the key:

- `minicomb` and `harbor` are the Sail apps in which the sandboxes of agents and of [solvers](../../write/harbor.md) run.
- The last one is the address of your machine, because LLMs ask from there. When it changes, run the command again. If the machine is at Sail too, give the name of its app instead.

Modal's sandboxes have no fixed address, so with Modal leave out all three. The key is then the only protection.

## 5. Register it

```sh
minicomb providers add plans --url ADDRESS
```

ADDRESS is the one from step 4, with `/v1` at the end. The command asks for the key from `config.yaml`. From now on, `plans:MODEL` works in every run on your machine. The name `plans` is only an example. This shows which models your plans have:

```sh
curl -H "Authorization: Bearer KEY" ADDRESS/models
```

## During a run

- **Cost.** A request on a plan has no price, so minicomb shows [an estimate](README.md#what-it-costs) of what the tokens would cost through an API.
- **Used up.** When one account is used up, the proxy goes on with the others. When all are, [the run ends and says when to come back](../../run/cli.md#minicomb-run-pipeline-path). `minicomb resume` then goes on with what is left.
- **Keys.** The sandbox of an agent has the key of the proxy, [like that of any provider](../harnesses/README.md#the-key). The login to your plan never leaves the proxy.

## If something does not work

| What you see | Why |
| --- | --- |
| Each request takes two minutes and ends with HTTP 502 | The proxy does not run, or listens on `127.0.0.1` only. At Sail, it needs `host: "0.0.0.0"`. To start it again, run only the last line of step 2 in `~/plans`: the rest would make a new key. |
| HTTP 403 | Who asks is not on the `--allowlist`. |
| HTTP 401, `Invalid API key` | The key is wrong. `minicomb providers add plans` takes another one. |
| `unknown provider for model` | No account of yours has this model. |

Any other proxy with an OpenAI-compatible API works in the same way: see [proxy](proxy.md).
