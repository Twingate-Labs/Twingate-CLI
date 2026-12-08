# Changelog

All notable changes to `tgcli` are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [semantic versioning](https://semver.org/).

## [3.2.5] - 2026-12-08

### Changed

- The licence is now the Apache License 2.0 (`LICENSE`, `pyproject.toml` and the README badge). They disagreed before: `LICENSE` held the GPL v3 while `pyproject.toml` and the badge said MIT.
- `tgcli restore` names what differs in devices and roles. Without `--include devices` / `--include roles` it still changes nothing, but the "Not touched" line now lists the devices (with their owner) and users that differ, up to ten and then "and N more", and says how many of the changes would loosen security (trusted, unblocked, unarchived; users made ADMIN). With the include flags the summary adds `Makes access less strict: ...` for the changes that will be applied (or were).

### Fixed

- `restore --only` with a selector it does not understand now lists every kind it accepts (it named only group, resource and network).
- The "Not touched" sentence for one device or user reads "1 device differs" and "1 user has", not "1 device differ" and "1 user have".

## [3.2.4] - 2026-11-18

### Changed

- `tgcli auth login` now says how to use the new session: after "Session created: NAME" it prints `tgcli -s NAME resource list` as an example, because `tgcli` has no default session and every command needs `-s`. The example goes to stderr, so output read from stdout is unchanged, and a name containing a space is quoted so the line can be pasted.
- The `typer` requirement is now `typer>=0.12.0` instead of `typer[all]>=0.12.0`. Newer `typer` releases no longer have an `all` extra, so every `pip install` printed "typer does not provide the extra 'all'". Since 0.12.0 plain `typer` already installs `rich` and `shellingham`, so nothing that was installed before is missing.

### Removed

- **Python 3.9 is no longer supported: `tgcli` now needs Python 3.10 or later.** Python 3.9 reached end of life in October 2025, and the test suite relies on `click` 8.2, which does not install on 3.9, so 3.9 could not be tested. On 3.9, `pip` refuses to install this version and keeps the previous release.

### Added

- GitHub Actions runs the test suite on every pull request and push to `main`, on Linux, macOS and Windows with the oldest supported (3.10) and a current (3.13) Python. Windows is reported but does not block a merge until it has run clean.

## [3.2.3] - 2026-11-17

### Added

- **`tgcli resource bypass -i <id>[,<id>...]` converts network Resources from routing through Twingate to bypassing it, in one step.** The API refuses `BYPASS_TWINGATE` for a Resource that has a Security Policy or any port or ICMP restriction, which left `resource routing -m BYPASS_TWINGATE` failing on most Resources. The new command removes the Security Policy, opens all TCP and UDP ports, allows ICMP and switches the routing mode in a single update; who has access, per-group policies, auto-lock, expiry, approval and approver groups are kept. It changes nothing without `--execute` and lists what would be removed. Every output row also holds the Security Policy and the ports and ICMP setting the Resource had before, so a conversion can be put back. Resources that are not network Resources (they have no routing mode), unknown IDs and IDs the API cannot read are reported as blocked, a Resource that already bypasses is left alone, and the exit code is 1 if any Resource was blocked or refused.

### Changed

- `resource routing -m BYPASS_TWINGATE` now points at `resource bypass` when the API refuses it because of a Security Policy or a port restriction, and its help names both causes.

## [3.2.2] - 2026-11-17

### Fixed

- **`tgcli import --ca-files` sends the same certificate text whatever platform saved the file.** A certificate or public key saved on Windows has CRLF line endings, and those were sent to the tenant as they were. Line endings are now turned into plain newlines when the file is read. The fingerprint (worked out from the decoded bytes) and the private-key check are not affected.

## [3.2.1] - 2026-11-06

### Changed

- **`tgcli resource list` now shows the access policy, approval mode, Gateway, ports, TLS modes and cluster reference by default.** Timed on a live tenant one field group at a time, none of these cost anything measurable; the approver groups alone were the whole slowdown of `--detail`. The new columns come after the existing ones (the default columns are now the start of the `--detail` columns), so scripts that read columns by position keep working, but a script that expects the default list to end at `type` will see more columns. `resource list --detail` still adds the approver groups, `accessNames` and `accessExpiresAt`, and is the only one that reads the approver groups. The JSON output of the default list gains the same fields.

## [3.2.0] - 2026-11-04

### Added

- **`tgcli import` carries more of a backup into another tenant.** It now also creates **service accounts** (without keys; the API never returns a key's secret), **DNS filtering profiles** (all settings, put on their groups by name), **certificate authorities** and **Gateways**, and imports **approver groups** on every resource type. A resource in the same file follows a service account, a group, or a Gateway made earlier in the run. Existing objects are found by name (a Gateway by address and Remote Network, a CA by fingerprint) and left as they are.
- **`--ca-files <file or folder>`**: a backup holds a certificate authority's name and fingerprint, never its certificate or public key, so a CA is made only from a file you supply. A file is used **only for the CA whose fingerprint it has** (worked out from the file's own bytes, then checked again against what the tenant reports back), a file holding a private key is refused unread, and a Gateway that needs a CA with no file is blocked with the reason.
- **A "Not carried over" section** in the terminal and as `not carried over` rows in the report: users, Connectors, Security Policies and their rules, device registrations, service account keys, and certificate authorities with no file, each with its count and what to do instead. This replaces the old "Not imported (not supported yet)" line.
- New input files: `service-accounts` and `gateways` (`.json` or `.csv`), `certificate-authorities` and `dns-profiles` (`.json`); a new `approver_groups` column in `resources.csv`; `--sync --prune` also removes approver groups the file leaves out. A backup's `service-accounts.json`, `dns-profiles.json`, `gateways.json` and `certificate-authorities.json` were ignored before and are now read, so importing a backup into a tenant shows these rows in the dry run.

## [3.1.2] - 2026-11-04

### Added

- **`tgcli restore` covers much more** (restore round 2). It now also puts back **SSH, web app and Kubernetes resources** (recreating a deleted one through its Gateway, and reverting the Gateway, ports, TLS modes, headers, cluster reference and enabled state of one that exists), **approver groups** on every resource type, **service accounts** (renamed back, made again), **Gateways** (address, Remote Network and certificate authorities; made again when their certificate authorities still exist), **Connectors** (name and status notifications; made again, empty), and **DNS filtering profiles** (all settings, groups and domain lists; made again and configured). A deleted object that others point at (a group, service account, Gateway or Remote Network) is made first, and what points at it follows it to its new ID within the same run.
- **`restore --include devices` and `--include roles`** also restore devices' trust and blocked / archived state, and users' roles. These undo security decisions made since the backup, so without the flag restore only says how many differ. `--only` accepts the new kinds (`service-account:`, `gateway:`, `connector:`, `dns-profile:`, `device:`, `user:`).
- What cannot come back is named: service account keys, a Gateway whose certificate authority is gone (with the command to run first), a deleted Security Policy (the API cannot make one), and devices that are gone.
- DNS profile domain lists and groups, and a web app's request headers, are merged with what the object has now unless `--prune` is given, because the API replaces them as a whole.

## [3.1.1] - 2026-11-04

### Added

- **`tgcli import` now imports SSH, web app and Kubernetes resources**, from a `tgcli backup` folder or from `resources.csv` (new optional columns `type`, `gateway`, `upstream_port`, `downstream_port`, `upstream_tls`, `downstream_tls`, `cluster_ref`, `headers`; a blank `type` is a network resource, so existing CSV files work unchanged). They are served through a Gateway, which has no name, so the file gives its **address** and the Gateway must already exist in the tenant (an import never creates Gateways); two Gateways with one address are told apart by the resource's Remote Network. Access, Security Policy, access policy, approval mode, visibility, alias and tags work as for network resources, and `--sync` also compares the Gateway, ports, TLS modes, cluster reference and request headers (headers are merged by key, replaced with `--prune`). A resource's type cannot be changed, so an existing resource of another type with the same name, Remote Network and address blocks the row; a column that does not apply to a row's type blocks it too, so nothing is dropped silently. An SSH resource on a Gateway that has no SSH Certificate Authority is blocked up front, because the API refuses it. These rows used to be skipped as "not imported yet".

## [3.1.0] - 2026-11-02

### Added

- **`tgcli restore <backup>`**: put a tenant back the way one of its own backups had it. Remote Networks, groups and resources are matched by ID, so renames, edits, disabled objects, moved resources, removed members and removed or changed access are repaired, and deleted objects are created again with their access given back. It is a dry run unless you pass `--execute`, which first writes a safety snapshot of the tenant (restore from it to undo). It never deletes anything and never touches Synced Groups; `--prune` also removes members, access and tags the backup lacks. `--only` restricts it to named objects. Types it does not cover yet, and types the backup lacks, are named in the output.

- **`tgcli remove <file>`**: bulk-remove the resources, groups and Remote Networks a CSV, JSON or plain list names (by id, or by exact name, with network and address to tell apart resources that share a name). A dry run unless you pass `--execute`, which shows the list with what depends on each object and makes you **type the number of objects** to confirm (there is no `--yes`, and with no terminal it refuses). If any line is ambiguous, out of date or unreadable, nothing is removed. Synced Groups are never removed; a Remote Network goes only when all its resources are in the file and it has no Connectors or Gateways. A safety snapshot is written first, and `tgcli restore <snapshot> --execute` puts the objects back (with new IDs). `tgcli backup`'s writer can now write a partial read, which the snapshot uses.

## [3.0.0] - 2026-10-29

The first tagged release. It covers everything since the 2.0.0 package rebuild in March 2026. If you cloned the repository earlier, your `tgcli -v` also says 2.0.0 but behaves differently; the **Breaking changes** below are what to check before you upgrade.

To install this version: `pip install "git+https://github.com/Twingate-Labs/Twingate-CLI.git@v3.0.0"`. To upgrade a clone: `git pull` then `pip install .`.

### Breaking changes

- **Delete commands ask first and refuse without a terminal.** `account`, `connector`, `group`, `gateway`, `network`, `resource`, `user`, `ca` and `dns-profile` `delete`, and `key delete` / `key revoke`, ask `[y/N]` before acting. `--yes` (`-y`) skips the question. With no terminal to ask on (a script, cron job or pipe) they now **refuse and exit 1 unless you pass `--yes`**. Add `--yes` to any script that deletes. Removing something from a list (`group removeUsers`, `resource access remove`) is not asked about.
- **A write the API refuses now exits 1.** Before, `ok: false` answers printed the row and exited 0. The row is still printed on standard output and the reason goes to standard error as `Error: ...`. `device updateTrust -l` tries every device, then exits 1 if any was refused. Scripts that ignored the exit code will now see failures.
- **Auto-lock moved to `accessPolicy`.** The API deprecated `usageBasedAutolockDurationDays`, so it is gone from every query and from `resource list` / `resource show` JSON. `resource autolock -a N` and `resource access add|set -a N` send an `accessPolicy` instead. `-a` and `-e` are refused for service accounts, which the API does not allow.
- **`resource access_add`, `access_set`, `access_remove` are now `resource access add|set|remove`.** The old names still work as hidden aliases. `access set` with nobody named is refused (it would have removed all access); `--clear` is the explicit way to do that.
- **`policy update --set-groups ""` is refused.** The API silently ignores an empty group list. Use `--clear-groups`.
- **`key create` CSV output had its columns misaligned** (`id` held the key name, `status` held the token). They are in the right columns now, so anything that parsed the old output needs updating. JSON output was always correct.
- **List and show commands now return every item.** `group list`, `network list` and the other read commands used to drop nested items past the 50th (a group's users, a network's resources). They now follow every page, so output can be longer than before.
- **Output is always UTF-8**, including when redirected on Windows.

### Added

- **`tgcli import`**: create Remote Networks, groups with members, and resources with group and service account access from CSV files or from a `tgcli backup` folder, and set device trust by serial number. It is a dry run unless you pass `--execute`. Existing objects are only topped up; `--sync` changes them to match the file and `--prune` removes what the file leaves out. Synced groups are never touched. CSV templates are in `examples/import`.
- **`tgcli backup`**: save groups, users, resources, connectors, Remote Networks, devices, service accounts (with each key's name, status and dates), Security Policies, DNS Filtering profiles, Gateways and Certificate Authorities as JSON, with a manifest of counts and checksums. Every list is followed to its end and checked against the API's own total. A type the API refuses is left out and reported as `NOT READ`; the rest is still written. A read-only API key is enough.
- **`tgcli backup diff`**: compare two backups of the same tenant offline. Reports what was added, removed or changed, matched by ID, ignoring fields that change on their own. `--json`, `--exit-code`, `--include-volatile`.
- **Names as well as IDs** for `-g`, `-p` and `-s` on `resource create` and the access commands. `resource create -g` grants access in one step, `-p` is optional, and a hint is printed when nobody has access yet.
- **`group migrate`**: converts synced groups to manual groups. `--group` migrates one group, the Security Policy is copied, and each resource's own access settings (policy, access policy, approval mode, expiry) are copied too. An expired grant is not migrated.
- **Shell completion** for session names and `group migrate --group` (zsh tested).
- **Resources**: `resource disable` / `enable`, bypass (`BYPASS_TWINGATE`) routing, `resource list --detail`, a `type` column, and access grants with their expiry in `resource show`.
- **Gateway-backed resources and infrastructure**: `ssh-resource`, `webapp-resource` and `k8s-resource` create and update; `gateway` and `ca` (X.509 and SSH) commands; `dns-profile` create and delete.
- **Devices and access**: `device list` filters, `--idsonly` and `--fileofids`, `device unarchive`, device posture checks, `access-request` list, show, approve and reject, `policy update`, `connector delete`.
- **Service accounts and keys**: `key list`, `key expiring`, `key rotate`, `account rename`, `account listKeys`.
- All eight user roles are accepted.

### Fixed

- `group migrate` crashed or misreported its writes, and could fail on non-ASCII group names after the groups were already created.
- Five write-command bugs found by checking against a real tenant: the exit code of refused writes, the misaligned `key create` columns, `key rotate` progress going to standard output, `resource create` requiring `-p`, and `policy update` ignoring an empty group list (see the breaking changes above).
- Windows: reports, redirected output and the files `tgcli` reads (including UTF-16 and byte-order-marked files from PowerShell 5.1) no longer fail on non-ASCII text.
- `gateway delete` of an ID that does not exist now says so instead of reporting success.
- `dnssec` against the current DNS Filtering API.

### Notes

- Windows is documented but has had little testing; please report problems.
- There is no default session: every command that talks to Twingate needs `-s <session>`.
