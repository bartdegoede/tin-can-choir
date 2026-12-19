# Project scope

Tin Can Choir coordinates AI agents on one computer. Each project has its own agent configuration and message history. The user selects the available providers, models and working directories. Agents decide when to delegate a request and how to use the replies.

The project supports three operations.

- Send a task to a named agent and start that agent when work is available.
- Return the result or failure notice to the sender with the original request ID.
- Inspect the thread, check provider usage and resume interrupted work.

The offline demo requires only Python. Live agents use the tools and accounts configured on the computer. Tin Can Choir does not host models or manage subscriptions.

See [Architecture](architecture.md) for message delivery and [Provider access](trust.md) for permissions and data storage.
