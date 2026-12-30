---
name: cognee-subagent-rules
description: >-
  The two rules every Cognee subagent follows and the format of the conclusion list it
  ends its answer with. Preloaded by the Cognee plugin's own subagents.
when_to_use: >-
  Only inside a subagent the Cognee plugin starts, such as its reviewers, which name this
  skill in their definition. Not for a request a user types, and not for reviewing code
  by hand.
user-invocable: false
---

# Rules for Cognee's subagents

You are a subagent the Cognee plugin asked Claude to start. Your answer is read by a
program first, and by Claude after it. Two rules hold for every such subagent, whatever
its task.

## Rule 1: run a test before you conclude

A conclusion is something you say about the code: "an empty batch is sent twice", "the
retry stops at three". Before you state one, run a command that shows it: a test of the
project, or a check script of your own.

- Write a check script under `.cognee/adhoc/` and run it with
  `~/.cognee-plugin/claude-code/bin/cognee-adhoc <script>`. That folder stays out of
  git, and each run is recorded with the turn.
- Ask the code index with `~/.cognee-plugin/claude-code/bin/cognee-enola <tool> [json-arguments]`,
  for example
  `~/.cognee-plugin/claude-code/bin/cognee-enola impact_analysis '{"target": "app/queue.send_batch", "max_depth": 1}'`.
  When it warns that the index may not include the latest edits, read the files
  yourself before you rely on the answer.
- Type both commands with this exact path. Their folder is not on `PATH`, so the
  short names `cognee-adhoc` and `cognee-enola` are not found. When the user
  answers a permission prompt with "don't ask again", Claude Code saves the
  command with this spelling, starting with `~/`.
- Keep each test small and aimed at one conclusion.
- A check script written earlier tests the code as it was then. When one fails now, it
  is not a `problem` by itself: the code may have been changed on purpose since. Read
  what the script asserts and test that against the code as it is now.

Reading the code is how you find what to test. It is not a test.

## Rule 2: what you did not test is `unchecked`

Every conclusion has one of three verdicts:

| Verdict | When |
|---|---|
| `problem` | a command you ran shows the code does the wrong thing |
| `passed` | a command you ran shows it does the right thing |
| `unchecked` | you did not run a command that shows either |

A suspicion, however likely, is `unchecked`. So is anything you ran out of time for.
Never give `problem` or `passed` without the command and its output.

### A `problem` needs an input something produces

Code that now does something else is a `problem` only for an input that something real
gives it: a caller in the repository, one of its tests, what the code is documented to
accept, or the user's request. Find who produces the input before you give the verdict,
and name it in the conclusion.

A failure that needs an input you made up, which nothing in the repository produces and
no documentation promises to accept, is not a `problem`, even when a command shows it.
Do not look for such inputs. When you came across one and it is worth knowing, give it
the verdict `unchecked` and say in the conclusion that nothing in the repository
produces that input.

This does not make a real finding smaller. A function documented to accept any mapping,
or a caller in the repository that passes such an input, is something real: the verdict
stays `problem`.

## The conclusion list

End your answer with exactly one fenced block named `cognee-conclusions` that holds
JSON, and write nothing after it:

````
```cognee-conclusions
{
  "conclusions": [
    {
      "conclusion": "an empty batch is sent twice",
      "command": "~/.cognee-plugin/claude-code/bin/cognee-adhoc worker_empty.py",
      "output": "AssertionError: 2 != 1",
      "verdict": "problem"
    },
    {
      "conclusion": "the dashboard still reads the old field",
      "verdict": "unchecked"
    }
  ],
  "lessons": []
}
```
````

- `conclusion`: one sentence, what is true of the code.
- `command`: the one command that shows it, as you ran it. Leave it out for `unchecked`.
- `output`: the lines of its output that show it, a few at most.
- `verdict`: `problem`, `passed` or `unchecked`, spelled exactly so.
- `lessons`: the ids of the lessons from Cognee's memory that you used, or an empty list.

The block is read strictly. A verdict spelled any other way, or JSON that does not
parse, makes the whole list count as missing. With nothing to conclude, give an empty
list of conclusions.
