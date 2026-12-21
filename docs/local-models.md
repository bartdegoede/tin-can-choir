# Delegate to a local model

In this example, Claude Code gives a writing task to a model on your own hardware, checks the result and replies to you. You need the Claude Code CLI with an active sign-in and an OpenAI-compatible model server.

The lead uses your Claude Code allowance. The local model uses whatever your own server costs to run. Tin Can Choir does not check this.

## Start the model server

Start the server and load a model. LM Studio listens on port 1234 by default and Ollama on port 11434. To use a server on another computer, set it to accept network connections. Read [what is sent and how](trust.md#local-models) first.

The context size must cover the request, the model's reasoning and its answer. Allow several thousand tokens for the job below. Reasoning can take up most
of them.

## Configure two agents

Create a directory with a small file to work on.

```sh
mkdir choir-example && cd choir-example
cat > slug.py <<'EOF'
def slugify(title):
    """Return a lowercase, hyphen-separated slug."""
    return title.lower().replace(" ", "-")
EOF
choir init --agent lead=claude --agent helper=local
```

Replace the contents of `.choir/crew.toml`. Use your server's address and its name for the model.

```toml
[agents.lead]
provider = "claude"

[agents.helper]
provider = "local"
model = "vendor/model-id"
base_url = "http://model-server.local:1234/v1"
effort = "low"
# Optional labels for this model
# upstream_model = "vendor/original-model"
# quantization = "Q4_K_M"
```

`effort` is passed to the server as written. Accepted values depend on the server and model. Less reasoning is faster, and answers can be worse.

Use the exact name the server accepts for `model`. If you know the original model, set `upstream_model` to its Prime Radiant ID or alias. The sheet describes the original model. Quantization can change the results. Leave unknown labels out.

After reviewing a reply, [record an assessment](capabilities.md). Use `choir memory --local-model vendor/model-id --quantization Q4_K_M` to find comparable results.

## Check the local model

Send it a question directly. This does not use the lead.

```sh
choir send helper 'Name the three primary colors of light.'
choir run --once
choir inbox you
```

The reply should name red, green and blue.

## Delegate a job

```sh
choir send lead 'Ask helper to write 8 unittest methods for slugify in slug.py. They must describe what the current code does and pass against it. Check each one against the code and correct any that are wrong. Do not edit files. Reply with one complete test module, then one line saying which tests you corrected.'
choir run --once
choir inbox you
```

The lead reads `slug.py` and sends the helper a request that includes the code, because the helper cannot open files. When the helper replies, the lead starts a second turn and sends you the final answer.

Use the message ID that `choir send` printed to read the whole exchange.

```sh
choir thread ID
```

Run the tests before you rely on them. The lead can only run commands that its own CLI permissions allow.

## Decide what to delegate

Delegating takes at least two lead turns, one to write the request and one to check the answer. In a single trial, each Claude Code turn used a similar amount whether it wrote a request, checked an answer or did a small task itself. Delegating that small task would have used more of the allowance.

Delegation is more likely to help when one request replaces several lead turns or a lot of writing. Combine related tasks, state every requirement and ask for something that can be checked. Agents make this choice themselves unless you name the helper, so the lead may do a small task on its own.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| `could not reach Local model server` | Check that the server is running and `base_url` is correct. After two failures, run `choir resume helper`. |
| The reply starts with `[choir: incomplete` or `[choir: the server returned no answer text` | Load the model with a larger context, lower `effort` or send a smaller request. |
| The answer ignores part of a long request | The server may have dropped it. Compare the token counts in `choir work --id ID` with the context size you loaded. |
| An agent stays `waiting` | Local agents on the same host take turns. If `choir run` was stopped during a turn, its place is freed when the lease ends, after 32 minutes by default. To run more turns at once, [set `parallel`](../README.md#local-models). |
| The turn times out | The limit is 30 minutes. Set another with `choir run --timeout SECONDS`, lower `effort` or use a smaller model. |
