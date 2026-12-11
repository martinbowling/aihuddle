# Plans

A plan says which agents run, in what order, and what each one does. It is one line:

```
claude:answer > codex:attack + gemini:break > claude:rewrite > codex:retest
```

## Grammar

- `>` separates steps. Steps run one after another.
- `+` separates the members of a step. Members of one step run at the same time (up to
  `--workers`, default 8).
- A member is `agent[:role][*count]`. `claude*2:answer` and `claude:answer*2` mean the same.

| Selector | Meaning |
|---|---|
| `claude`, `codex`, `deep` | an agent by name; it must be in the run's roster |
| `all` | every agent in the roster |
| `others` | every agent except the first (or the first, if it is alone) |
| `@1`, `@2`, ... | a position in the roster, wrapping around: with two agents `@3` is `@1` |

A count must be 1 to 8. Each copy is an independent call.

Default roles: the first step is `answer`. A later step with no role is `improve` if the
previous step had exactly one call, and `final` if it had more.

```bash
huddle "task" -p "claude > codex + gemini > claude" --dry-run
```

prints `claude:answer > codex:improve + gemini:improve > claude:final`.

## The roster

The roster is the ordered list of agents a run may use:

1. `-a claude,codex,gemini` if given;
2. otherwise `roster = [...]` from your config;
3. otherwise every installed agent that can run read-only, in this order: claude, codex,
   gemini, qwen, copilot, opencode, droid, goose. With `--write`, the write-only agents (amp,
   crush, cursor-agent, agy) join at the end.

Agents in the config roster that cannot run here (not installed, or write-only in a run without
`--write`) are skipped with a warning; agents passed with `-a` must all be usable.

Every named agent in a plan must be in the roster. Positions (`@1`) and `all`/`others` are
resolved against it, so formations adapt to whoever you pass with `-a`. A write-only agent can
only take writing roles (`build`, `fix`, custom roles with `writes = true`): for any other role
`all`, `others` and `@N` pass over it, and naming it directly is an error. So
`-a amp,claude -p ship --write` resolves to `amp:build > claude:attack > amp:fix > claude:retest`.

The plan comes from `-p`, else `default_plan` in your config, else `panel` with two or more
agents and `solo` with one. `-p` accepts a plan string, a formation name, or the name of a plan
saved in your config.

## What each member sees

Each call gets the task (and any `--attach` text), the work so far, and its role's
instructions.

- Most roles see the latest answers plus everything said about them since.
- `retest`, `final`, `note` and `gaps` see every earlier call.
- `plan` and `scout` see no earlier calls: a scout gets only its own lead.

When an agent that supports sessions writes the answer again later in the plan (an
answer-kind role: `answer`, `improve`, `rewrite`, `final`, `build`, `fix`), and it has only one
call in that step, huddle resumes its session. The agent then remembers its own earlier turns
and is only sent what it has not seen yet. Reviewing roles (`review`, `attack`, `break`,
`retest`, `note`, `plan`, `gaps` and custom roles of kind `aux`) always start a fresh session
with the full context, so in `claude > claude:attack > claude:rewrite` the attacker judges the
answer with fresh eyes, and the rewrite then continues the session that wrote the answer.
Agents without sessions (`crush`, `cursor-agent`, and custom command agents) get the full
context every time. `--dry-run` lists the calls that will continue a session.

## Which answer is printed

The final answer is the output of the last step that ran an answer-kind role (`answer`,
`rewrite`, `improve`, `final`, `build`, `fix`). If that step had several members, each one's
answer is printed under its agent's name. Anything after it (`retest`, `note`, a review) is
printed below as a note.

## Early stop

If every call in a step is a gate role (`attack`, `break`, or a custom role with `gate = true`)
and every one replies exactly `PASS`, the remaining steps are skipped. The answer before them
stands, and the run reports `stopped_early`; the `PASS` replies are not printed as notes. If a
call in that step failed, the step does not count as passed and the plan carries on.

## Scouting

`plan` and `gaps` return a JSON list of leads, each `{"lead", "where", "hit"}`. In the next
`scout` step huddle runs one call per lead (up to 8), handing leads to the step's agents in
turn. If no planning step ran, each scout gets the whole task. If `gaps` returns `[]`, the next
scout step has nothing to do and is skipped.

## Roles

An answer-kind role produces a candidate final answer; a comment-kind role comments on one.

| Role | Kind | Sees | Writes | What the agent does |
|---|---|---|---|---|
| `answer` | answer | latest work | no | answers the task |
| `review` | comment | latest work | no | what each answer got right and wrong |
| `attack` | comment, gate | latest work | no | one to three material flaws, tested; or `PASS` |
| `break` | comment, gate | latest work | no | strongest case against the key premise; or `PASS` |
| `rewrite` | answer | latest work | no | weighs the objections, outputs the repaired answer |
| `retest` | comment | everything | no | which objections were resolved, which survive |
| `improve` | answer | latest work | no | rewrites the draft in full, ends with `OPEN QUESTION:` |
| `final` | answer | everything | no | one final answer from all the work |
| `note` | comment | everything | no | disagreements and ideas left out of the final |
| `plan` | comment (leads) | nothing | no | 4 to 8 leads as JSON |
| `gaps` | comment (leads) | everything | no | 2 to 5 follow-up leads as JSON, or `[]` |
| `scout` | comment, one call per lead | its lead | no | concrete findings for one lead, or `NO HIT` |
| `build` | answer | latest work | with `--write` | makes the change, runs the checks, reports |
| `fix` | answer | latest work | with `--write` | fixes valid review objections, reruns the checks |

Add your own in the config; see [config.md](config.md#roles).

## Formations

| Name | Plan |
|---|---|
| `solo` | `@1:answer` |
| `panel` | `all:answer > all:review > @1:final > @1:note` |
| `gauntlet` | `@1:answer > @2:attack + @3:break > @1:rewrite > @2:retest` |
| `relay` | `@1:answer > @2:improve > @3:improve > @1:final > @2:note` |
| `scout` | `@1:plan > all:scout > @1:gaps > all:scout > @1:final` |
| `ship` | `@1:build > others:attack > @1:fix > @2:retest` |

```bash
huddle plans
```

## More recipes

Ask the same agent twice and merge:

```bash
huddle "Name this library" -p "claude*3 > claude:final"
```

A security pass with a custom role (defined in your config):

```bash
huddle "Review the upload handler" -p "claude > codex:security + gemini:attack > claude:rewrite"
```

Have the reviewers check a build before the fix, with Codex as the lead:

```bash
huddle "Make the CSV export stream rows instead of buffering" -p ship -a codex,claude --write
```

Investigate with two agents only:

```bash
huddle "Where does the 2s startup delay come from?" -p scout -a claude,codex
```
