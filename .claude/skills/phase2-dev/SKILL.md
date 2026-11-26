---
name: phase2-dev
description: Drive ReDoWebs Phase 2 development from docs/phase2-workflow.md — pick the next ready task, run it through the phase2-developer → phase2-tester (haiku) → phase2-reviewer (sonnet) loop, update the board, commit locally, and stop at user gates. Use when the user types /phase2-dev or asks to continue Phase 2 development.
---

# Phase 2 development loop (you are the lead)

You manage the work, you don't write feature code yourself. The board `docs/phase2-workflow.md` is the source of truth. Read it first, every time.

Arguments (optional): a task id to run (`T2.2`), `next` (default: one task), or `milestone` (keep going until the milestone's user gate or a block).

## Each task

1. **Pick.** Take the first `todo` task (or the requested one) whose deps are all `done`. If none is ready, say what's blocking it (usually a USER GATE) and stop. Set it to `in_progress` on the board.
2. **Develop.** Spawn the `phase2-developer` agent. If that agent type isn't available yet in this session, use `general-purpose` and tell it to read and follow `.claude/agents/phase2-developer.md`. Give it:
   - the task id and the full task row;
   - the relevant plan and PRD sections (paths + headings);
   - findings from earlier rounds, if any.
3. **Test.** Spawn `phase2-tester` (fallback: `general-purpose` with `model: haiku`, told to follow `.claude/agents/phase2-tester.md`). Give it the developer's report and the last logged test count. On FAIL, send the failures back to the developer. At most 2 rounds.
4. **Review.** Spawn `phase2-reviewer` (fallback: `general-purpose` with `model: sonnet`, following `.claude/agents/phase2-reviewer.md`). Give it the developer's report and the tester's verdict. On CHANGES, send the findings to the developer, then re-test, then re-review. At most 2 rounds.
5. **Close.**
   - **Approved + PASS:** set the task to `done`, add a Log row (date, task, result, test counts), then commit locally with only this task's files: `git add <files>` + `git commit -F <msg file>`. The message is `Phase 2 Tn.m: <title>`, with the Co-Authored-By line from the session's attribution reminder. **Never push.**
   - **Loop limit hit:** set `blocked (reason)`, keep the diff uncommitted, and stop to ask the user.
6. **Milestone done?** Update `docs/PROGRESS.md` (one short entry).
7. **Next task is a USER GATE?** Stop and hand the user exact, copy-paste steps (commands or Swagger steps, expected result, which cheap model to use). The user runs these themselves.

## Hard rules
- **No paid AI calls by any agent.** No generations, `/api/v1/debug/*`, `image_trial.py --run`, uvicorn or queue-worker runs. Real runs are USER GATES, and the user does them with `openai/gpt-4o-mini` (images: `google/gemini-2.5-flash-image` until M0 picks the default).
- **One task at a time.** The agents share one working tree; don't run two developers in parallel.
- Relay to the user what matters from each agent (their reports aren't shown to the user). Keep it to a short line per stage, then a final summary: tasks done, test counts, commits, what's next or blocked.
- Don't change the board's task definitions on your own. If a task needs splitting or re-scoping, propose it to the user.
