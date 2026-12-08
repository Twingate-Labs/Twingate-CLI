# AGENTS.md — using this repository with an AI assistant

This file is for AI coding assistants (Claude Code, Claude, Copilot, Cursor and similar) that
help an administrator **run `tgcli`** against a Twingate tenant, or that help a developer
**change the code** in this repository. Human readers should start with [README.md](README.md).

Read the warning banner in [README.md](README.md) and pass it on: `tgcli` is a community tool,
provided as-is with no support or warranty, and not a supported Twingate product or official
documentation. It is a command-line client for the Twingate Admin API and can change a live
tenant, including deleting Resources, Groups and Remote Networks, so the rules in
[Secrets and live changes](#secrets-and-live-changes) matter more than anything else here.
Official product documentation lives at <https://www.twingate.com/docs>. When this repository
and the official documentation disagree, the official documentation wins. Tell the admin about
the disagreement.

Use is governed by the [Apache License 2.0](LICENSE), including its "AS IS", no-warranty
(Section 7) and limitation-of-liability (Section 8) terms. Remind the admin to try anything new
on a non-production tenant first, and do not describe `tgcli` as supported or endorsed by
Twingate.

## What this repository contains

| Path | What it is | When to read it |
|---|---|---|
| [README.md](README.md) | Install, quick start, global options, and every command group with examples | First, and again before you suggest a command |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each release, including behaviour changes | When the admin's version is not the latest |
| [examples/import/](examples/import/README.md) | CSV templates for `tgcli import` | Before you write an import file |
| [examples/remove/](examples/remove/README.md) | A sample file for `tgcli remove` | Before you write a removal file |
| [scripts/](scripts/) | Stand-alone helper scripts (Bash) | Only when the admin asks for one |
| `src/tgcli/commands/` | One Typer app per command group | To see exactly what a command sends |
| `src/tgcli/queries/` | The GraphQL queries and mutations the CLI uses | To check which fields a command reads or writes |
| `src/tgcli/importer/`, `restore.py`, `removal.py`, `backup.py` | The planning and applying logic behind `import`, `restore`, `remove` and `backup` | When changing those commands |
| `tests/` | Unit tests and command tests that run against a fake tenant (`tests/fake_tenant.py`) | Before and after any code change |

## tgcli in brief

- **Install:** Python 3.10 or newer. See [README.md](README.md#installation). On Windows see
  the Windows notes in the README; output is always UTF-8.
- **Sessions:** `tgcli auth login` saves a tenant name and API key in the operating system's
  keychain under a session name. **Every command that talks to Twingate needs `-s <session>`,
  placed before the command.** There is no default session. `tgcli auth list` shows what is
  saved.
- **Output:** `-f JSON` (default), `-f CSV` or `-f DF`. Standard output carries the result
  only; progress and advice go to standard error, so output can be piped or parsed.
- **Exit codes:** `0` when the command did what was asked. `1` when the API refused a change,
  something was blocked, or any part of a bulk command failed. A refusal is printed in full on
  standard output and repeated on standard error as `Error: ...`.
- **IDs and names:** Twingate IDs are base64 strings (for example `UmVzb3VyY2U6MQ==`). Many
  commands also accept an exact name; capitalisation counts, and a name that matches more than
  one object is refused rather than guessed.
- **Rate limits:** the API allows roughly 60 reads and 20 writes a minute. The CLI waits and
  retries on HTTP 429, so a large bulk run pauses; that is normal.

## How to help an admin choose a command

Ask these questions, or infer the answers from what the admin has shown you, before you
recommend anything:

1. **Which tenant, and which session?** Never assume. Ask which session name to use with `-s`.
2. **Read or change?** Listing and showing are safe. Anything else changes the tenant.
3. **One object or many?** One object: the single-object commands (`resource`, `group`,
   `user`, ...). Many: a bulk command (`import`, `remove`, `restore`, `group migrate`,
   `resource bypass`, `device updateTrust -l`).
4. **Is it a new tenant, or repairing this one?** Copying objects into another tenant is
   `tgcli import`. Putting the *same* tenant back the way an earlier backup had it is
   `tgcli restore`. They match objects differently, so do not mix them up.
5. **Is there a backup?** Before any bulk change, run `tgcli backup` (read-only) and keep the
   folder. `restore` and `remove` also write their own safety snapshot before they change
   anything.

| The admin wants to... | Use |
|---|---|
| See what exists | `resource`, `group`, `user`, `network`, `connector`, `device`, `account`, `gateway`, `ca`, `policy`, `dns-profile` with `list` and `show` |
| Create or change one object | The same command groups; Gateway-backed Resources use `ssh-resource`, `webapp-resource` and `k8s-resource` |
| Give or take access | `resource access add \| set \| remove` (`set` replaces everything, so it is destructive) |
| Rotate or inspect service account keys | `key` and `account` |
| Find who can reach what | `mappings` |
| Capture the tenant's configuration | `backup`, and `backup diff` to compare two backups |
| Undo damage in this tenant | `restore` |
| Build a tenant from a file or from another tenant's backup | `import` |
| Delete many objects | `remove` |
| Move Synced Group access to another identity provider's groups | `group migrate` |

Read the README section for a command before you suggest flags. Do not invent flags: run
`tgcli <group> <command> --help` if you are unsure.

## How the safe commands behave

Knowing which commands ask, and which only show, lets you describe the risk accurately.

- **Read-only:** every `list`, `show`, `mappings`, `backup`, `backup diff`, `device posture`.
- **Dry run by default (nothing changes without `--execute`):** `import`, `restore`, `remove`,
  `group migrate`, `resource bypass`. Always run the dry run first, show the admin the
  output, and only then run it again with `--execute` after they approve.
- **`remove` is the most dangerous command.** With `--execute` it prints the list and the
  admin must type the number of objects to confirm, so it cannot be run unattended on purpose.
  Never try to script around that confirmation.
- **Single deletes ask first.** `delete` commands ask `[y/N]`. With no terminal to ask on, they
  refuse unless `--yes` is passed. Do not add `--yes` unless the admin has approved that exact
  delete.
- **Bulk commands snapshot first.** `restore --execute` and `remove --execute` write a backup
  of the tenant as it is, and print how to undo. Do not use `--no-snapshot` unless the admin
  asks.
- **Nothing is deleted by `import` or `restore`.** `--sync` and `--prune` make them change or
  remove things inside objects that exist (members, access, tags). Treat those two flags as
  changes that need the admin's approval.
- **`restore` keeps security reversals opt-in.** A device's trust and blocked state, and a
  user's role, are only put back with `--include devices` and `--include roles`, because that
  can undo a security decision made since the backup. A plain restore only reports them.

## Secrets and live changes

- **Never put an API key in chat, in a file, in generated code or in a command you run.** The
  login command takes the key as an argument (`tgcli auth login -a <key> -t <tenant> -s
  <session>`), which lands in shell history. Ask the admin to run the login themselves in
  their own terminal, then continue with `-s <session>`. If they paste a key into the chat,
  tell them to rotate it.
- **Use the narrowest key that works.** A read-only key is enough for `list`, `show`,
  `mappings` and `backup`. Ask for a Read & Write key only for the commands that change
  things.
- **Never run a command that changes the tenant without first showing the exact command and
  getting the admin's approval.** That includes every `create`, `update`, `delete`, `revoke`,
  `rotate`, `block`, `archive`, `access ...`, and every command with `--execute`. Reads are
  fine once the admin has logged in.
- **Backups, reports and snapshots contain user emails and device details**, and import and
  removal files can name customer objects. Keep them out of version control and out of chat.
  Service account keys and Connector tokens are never in a backup, and you should not ask for
  them.
- **Do not paste real tenant output into issues or pull requests.** Replace names, emails and
  IDs with placeholders first.
- On headless Linux the keychain may need a fallback backend; the README explains it. That
  fallback stores the key in a plain file, so say so.

## Adapting the examples

The README and the example files use made-up values. Replace each one with the admin's real
value, and never leave an example value in a command you run:

| Example value | Meaning | Replace with |
|---|---|---|
| `acme` | Tenant name (the first label of `acme.twingate.com`) and session name | The admin's tenant name and chosen session name |
| `YOUR_API_KEY` | An API key | Never fill this in yourself; the admin runs the login |
| `UmVzb3VyY2U6MQ==` and similar base64 strings | Object IDs | A real ID from a `list` command |
| `Engineering`, `Wiki`, `Contractors` | Group, Resource and policy names | The admin's own names (exact spelling and capitals) |
| `./twingate-backup-acme-...` | A backup folder written by `tgcli backup` | The folder the admin actually has |

## Known limits

These come up often. Do not promise what the API cannot do:

- **Security Policy rules cannot be created through the API.** A deleted policy can only be
  named; recreate it in the Admin Console.
- **A device whose serial number is verified cannot be untrusted through the API.** The row
  fails and the device is left as it was.
- **Service accounts cannot have an expiry, auto-lock or approval mode on a grant.** The CLI
  refuses the combination.
- **A bypass Resource cannot have a Security Policy or port restrictions.**
  `resource bypass` clears them; there is no command to put the ports back.
- **Synced Groups belong to the identity provider.** `restore`, `import` and `remove` never
  change their names or members.
- **Connectors and Gateways are only registered, not deployed.** After a restore or import the
  software still has to be installed with new tokens.
- **A restore cannot bring back secrets.** Service account keys and Connector tokens must be
  created again.

## Working on the code

If the admin asks you to change `tgcli` itself:

- Set up with `pip install -e ".[dev]"` and run `python -m pytest`
  (`python -m pytest --no-cov` is faster). CI runs the same tests on Linux, macOS and Windows
  with Python 3.10 and 3.13; a change should pass on all of them.
- Tests never contact a real tenant: they use `tests/fake_tenant.py` and the mocks in
  `tests/conftest.py`. Add a test for every behaviour you add or fix, and make it fail first.
- Keep standard output the result alone. Messages, hints and progress go to standard error.
- A command that changes more than one thing attempts all of them, then exits `1` if any
  failed. A refusal from the API exits `1` too.
- New destructive or bulk commands must be a dry run by default, name what they will change,
  and write a report.
- Keep the Python requirement at 3.10 or newer. Typer help output differs by version and
  environment, so tests must not depend on colour or box-drawing characters.
- **Releasing:** the version is in three places (`pyproject.toml`, `src/tgcli/__init__.py` and
  the `# tgcli version X` line in the README) and must change together, with a
  `## [X.Y.Z] - date` heading in [CHANGELOG.md](CHANGELOG.md) (`tests/test_version.py` checks
  it). Commit, tag `vX.Y.Z`, push the commit and the tag, and only then create the GitHub
  release. Do not push, tag or release unless the maintainer asks.
- **Before any commit that will be public:** scan the whole tree for API keys, tokens, tenant
  names, customer names and personal paths, and check that no backup, report or customer file
  is staged.

## Related tools

The public [twingate-assistant](https://github.com/Twingate-Solutions/twingate-assistant)
plugin for Claude Code adds Twingate product knowledge and current documentation summaries. It
pairs well with this repository but is not required.
