# Interface and documentation

## Terminology

Use **Tin Can Choir** for the product, `tin-can-choir` for the Python package and `choir` for the command. Runtime labels are defined in `choir/identity.py`.

- An **agent** is a named entry in `crew.toml`.
- A **turn** is one run of an agent with one or more messages.
- A **thread** contains a request, related messages and replies.
- A **held** agent is paused until someone runs `choir resume AGENT`.

## Writing

Start with what the software does. Describe the input, the command and the expected output. Keep project motivations, slogans and analogies out of interface text and setup instructions.

Distinguish simulated responses from provider calls. Identify operations that can incur charges. When information is missing, say which value the provider did not report. For errors, name the affected operation and give the next available action.

## Board

Use the system fonts and colors defined in `choir/board_style.css`. Use monospace for commands and IDs. Include text labels for agent state and metered providers so the information remains available without color.
