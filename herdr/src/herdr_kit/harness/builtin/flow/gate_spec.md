## Spec check (strict): does this diff do what the task says?

The task this flow implements is in `$task_path`. Its acceptance criteria are:
$criteria

Judge the diff against EVERY criterion above, in addition to your usual focus. For each
criterion, decide one status and give concrete evidence (file:line, test name, or command
output):
- met: the diff satisfies it, and the evidence shows it.
- unmet: the diff does not satisfy it, or contradicts it.
- unverifiable: you cannot confirm it from the diff, the tests, or the evidence you have.

Strict rule: only "met" counts. Let N be the number of criteria that are unmet or
unverifiable. Post one finding per unmet or unverifiable criterion (which criterion, why,
and what would satisfy it), then record your verdict with N:
    herdr-flow verdict $repo $role $tag --pass --spec-unmet N   # only if N is 0 and nothing else blocks
    herdr-flow verdict $repo $role $tag --fail --spec-unmet N
A --pass with N above 0 is recorded as a fail by herdr-flow.
