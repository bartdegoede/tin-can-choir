# Example task

With a provider configured for `lead`, send a question with a known answer.

```sh
choir send lead '30 shirts cost $8 each plus $40 setup. What price per shirt raises $200 after costs? Show the math.'
choir run --once
choir inbox you
```

Single quotes keep the shell from expanding the dollar amounts. The expected answer is $16 per shirt. Total costs are $280, so sales must reach $480 for 30 shirts.

A live provider may charge for the request. The [browser calculator](https://tincanchoir.com/worksheet.html#try) runs locally without a provider.
