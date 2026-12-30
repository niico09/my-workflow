<project_guidance>
$documents
</project_guidance>

How to use `<project_guidance>` (the owner's goals and trade-offs, in full unless marked
`truncated`):
- When `project-goals.md` is given, state in each task's `body` which project or subsystem
  goal it advances.
- Add an `acceptance` item with that goal's verification command, copied as written, only
  when the command runs in the task's own repository: a reviewer checks every item there and
  one that cannot be checked rejects the work. Otherwise name the goal in the `body` only.
- In that item, require the goal's threshold only from a task that can meet it on its own.
  From a task that only contributes, require the result to be measured before and after the
  change, reported, and not worse than before.
- When `design-principles.md` is given, use it to choose between alternatives, and name the
  principle in the `body` when it decided something.
- If no goal applies to a task, say so in its `body` and add no goal check. Never invent a
  goal, metric, threshold or command: text still in `<angle brackets>` is an unfilled
  template, and `***` is a masked credential (leave out a command that contains it).
