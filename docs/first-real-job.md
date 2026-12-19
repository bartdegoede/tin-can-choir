# A first real job

Once an agent is on a real lane (see the README section "Real provider
setup"), this small job checks the whole round trip against an answer you
can work out by hand.

It is the free, simulated shirt fundraiser from
[tincanchoir.com/#try](https://tincanchoir.com/#try):

```sh
# after setting [agents.lead] provider = "claude" (or "codex" or "muse")
choir send lead '30 shirts cost $8 each plus $40 setup. What price per shirt raises $200 after costs? Show the math.'
choir run --once
choir inbox you
```

Keep the single quotes. Inside double quotes, your shell would treat `$8`
and `$40` as variables and send the question with the dollar amounts
missing. The answer should come back as $16 per shirt: costs are
30 × $8 + $40 = $280, the goal is $280 + $200 = $480, and $480 ÷ 30 = $16.

That turn runs under your own provider subscription and its normal
permission settings.
