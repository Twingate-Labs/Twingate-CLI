"""Decide, from the file and what the tenant already has, what an import would do. Pure: no API calls, nothing written.

Rules that hold throughout:
  * an object that already exists is never changed. It is only added to: missing group members, missing resource access.
    (With ``sync`` it is also brought in line with what the file states; with ``prune`` it also loses what the file omits.)
  * Synced Groups are never modified (their members belong to the identity provider).
  * a reference that cannot be resolved to exactly one object is never guessed. If the row cannot be made correctly
    without it (its Remote Network, its Security Policy) the row is blocked; if only an optional extra is lost (a member
    who has left, an access grant to a group that does not exist) the row proceeds and says what it left out. Leaving
    something out never gives anyone more access than the file describes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from tgcli.importer.cafiles import CaFiles, normalize
from tgcli.importer.load import GROUP, NETWORK_RESOURCE, RESOURCE_TYPES, SERVICE_ACCOUNT, SSH, TYPENAMES, GroupSpec, ResourceSpec, Specs
from tgcli.importer.state import State
from tgcli.importer.sync import gateway_resource_changes, grant_changes, resource_changes
from tgcli.queries import certificate_authorities as ca_queries
from tgcli.queries import restoring as w

CREATE, UPDATE, EXISTS, SKIP, BLOCKED = "create", "update", "exists", "skip", "blocked"
TYPE_WORDS = {"NETWORK": "network", "SSH": "SSH", "WEB_APP": "web app", "KUBERNETES": "Kubernetes"}
TYPE_PHRASES = {"NETWORK": "a network resource", "SSH": "an SSH resource", "WEB_APP": "a web app resource", "KUBERNETES": "a Kubernetes resource"}


@dataclass
class Ref:
    """An object this run creates that a later row points at. It becomes the new object's ID once the row that creates it has run."""

    kind: str  # "network", "group", "service account", "ca", "gateway" or "dns profile"
    name: str


@dataclass
class Step:
    """One write for a row that does something the standard row kinds do not (``tgcli restore`` of a service account, a device...)."""

    query: str
    variables: dict  # may hold Refs
    field: str  # the mutation's field in the reply, which holds ok / error / entity
    remember: Optional[tuple] = None  # (kind, name): this step creates that object, so later rows can point at it
    expect_fingerprint: Optional[str] = None  # a certificate authority this step makes must come back with this fingerprint, or the row fails


@dataclass
class Grant:
    """One principal's access to a resource, with the IDs resolved. ``group_id`` is None for a group this import creates.

    ``group`` is the name of a group, or of a service account when ``kind`` says so (service accounts are never created).
    """

    group: str
    group_id: Optional[str]
    kind: str = GROUP
    policy_id: Optional[str] = None
    access_policy: Optional[dict] = None
    approval_mode: Optional[str] = None
    expires_at: Optional[str] = None


@dataclass
class Row:
    kind: str  # "remote network" | "group" | "resource"
    name: str
    action: str
    spec: Any
    detail: str = ""
    warnings: list = field(default_factory=list)
    existing_id: Optional[str] = None
    policy_id: Optional[str] = None  # a group's or resource's Security Policy
    gateway_id: Any = None  # the Gateway an SSH, web app or Kubernetes resource is served through (a Ref when this run creates it)
    network_id: Optional[str] = None  # None when the network is created by this import
    member_ids: list = field(default_factory=list)  # users to add
    grants: list = field(default_factory=list)  # Grants to add
    device_ids: list = field(default_factory=list)  # devices whose trust is to be changed
    # --sync / --prune, existing objects only:
    group_policy_id: Optional[str] = None  # a group's Security Policy to set
    remove_member_ids: list = field(default_factory=list)  # users to take out of a group
    resource_update: dict = field(default_factory=dict)  # resourceUpdate variables (what differs)
    grant_updates: list = field(default_factory=list)  # Grants whose settings change (only the changed ones are set)
    remove_access_ids: list = field(default_factory=list)  # principals whose access is removed
    # `tgcli restore` only (it matches by ID, so it can also put back a changed name or setting):
    network_update: dict = field(default_factory=dict)  # remoteNetworkUpdate variables: name, location, isActive
    group_update: dict = field(default_factory=dict)  # groupUpdate variables sent with the first call: name, isActive
    move_to_network: Optional[str] = None  # name of a Remote Network this run creates, which an existing resource goes back into
    backup_id: str = ""  # the ID the object has in the backup being restored
    approvers_add: list = field(default_factory=list)  # group IDs (or Refs) to make approvers of a resource
    approvers_remove: list = field(default_factory=list)
    steps: list = field(default_factory=list)  # Steps, for the kinds of row that are not a network, group, resource or device
    loosens: list = field(default_factory=list)  # restore of a device or role: what the row makes less strict ("trusted", "unblocked", "unarchived", "made ADMIN")
    # filled in by apply
    status: str = ""
    id: str = ""
    error: str = ""


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _expired(expires_at: str) -> bool:
    try:
        when = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when <= datetime.now(timezone.utc)


def _blocked(kind: str, spec: Any, reasons: list) -> Row:
    return Row(kind, spec.name or "(no name)", BLOCKED, spec, "; ".join(reasons))


def _resolve_policy(state: State, name: Optional[str], what: str) -> tuple:
    """(policy id, problem). No name means no policy to resolve."""
    if not name:
        return None, None
    matches = state.policies.get(name, [])
    if not matches:
        return None, f"{what} Security Policy '{name}' does not exist in this tenant"
    if len(matches) > 1:
        return None, f"{what} Security Policy '{name}' matches {len(matches)} policies"
    return matches[0]["id"], None


def _resolve_gateway(spec: ResourceSpec, state: State, new_gateways: Optional[dict] = None) -> tuple:
    """(Gateway id, problem). A Gateway has no name, so the file gives its address; the resource's Remote Network settles a repeat.

    A Gateway this run creates counts too, and comes back as a Ref. ``new_gateways`` maps address -> [(Remote Network, Ref, has an SSH CA)].
    """
    if not spec.gateway:
        return None, None  # only a Kubernetes resource can have none
    found = [(
        (g.get("remoteNetwork") or {}).get("name"), g["id"], bool(g.get("sshCA")),
    ) for g in state.gateways.get(spec.gateway, [])]
    found += [(network, ref, has_ssh) for network, ref, has_ssh in (new_gateways or {}).get(spec.gateway, [])]
    if len(found) > 1:
        local = [g for g in found if g[0] == spec.network]
        found = local or found
    if not found:
        return None, (
            f"Gateway '{spec.gateway}' does not exist in this tenant (create it with `tgcli gateway create`, "
            "or put the address it has here in the file; an import also creates Gateways from a gateways file)"
        )
    if len(found) > 1:
        return None, f"{len(found)} Gateways in this tenant have the address '{spec.gateway}', so which one is meant cannot be told"
    if spec.type == SSH and not found[0][2]:
        return None, f"Gateway '{spec.gateway}' has no SSH Certificate Authority, and the API only serves an SSH resource through one that has"
    return found[0][1], None


def _plan_networks(specs: list, state: State, rows: list) -> dict:
    """Returns name -> action for networks this plan will create, so resources can rely on them."""
    seen: dict = {}
    planned: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("remote network", spec, spec.problems))
            continue
        if spec.name in seen:
            rows.append(_blocked("remote network", spec, [f"same name as {seen[spec.name]}"]))
            continue
        seen[spec.name] = spec.source
        found = state.networks.get(spec.name, [])
        if len(found) > 1:
            rows.append(_blocked("remote network", spec, [f"the tenant has {len(found)} Remote Networks with this name"]))
        elif found:
            rows.append(Row("remote network", spec.name, EXISTS, spec, "already exists", existing_id=found[0]["id"]))
        else:
            planned[spec.name] = True
            rows.append(Row("remote network", spec.name, CREATE, spec, f"{spec.network_type.lower()}, {spec.location}"))
    return planned


def _plan_group(spec: GroupSpec, state: State, sync: bool = False, prune: bool = False) -> Row:
    if spec.type == "SYNCED":
        return Row("group", spec.name, SKIP, spec, "Synced Group: its members come from your identity provider, so it is never created or changed")
    if spec.type != "MANUAL":
        return Row("group", spec.name, SKIP, spec, f"{spec.type.title()} group: not imported")
    policy_id, problem = _resolve_policy(state, spec.security_policy, "the group's")
    if problem:
        return _blocked("group", spec, [problem])

    candidates = [(email, {n["id"] for n in state.users.get(email.lower(), [])}) for email in spec.members]
    matches = state.groups.get(spec.name, [])
    manual = [n for n in matches if n["type"] == "MANUAL"]
    if len(manual) > 1:
        return _blocked("group", spec, [f"the tenant has {len(manual)} Manual Groups with this name"])
    if not manual and matches:
        kinds = ", ".join(sorted({n["type"].lower() for n in matches}))
        return Row("group", spec.name, SKIP, spec, f"a {kinds} group with this name already exists here; nothing created or changed")
    have = state.group_members.get(manual[0]["id"], set()) if manual else set()
    warnings: list = []
    member_ids: list = []
    for email, found in candidates:
        if found & have:
            continue  # already a member (this also settles an email that two users share)
        if not found:
            warnings.append(f"member not found: {email}")
        elif len(found) > 1:
            warnings.append(f"member matches {len(found)} users, not added: {email}")
        else:
            member_ids.append(next(iter(found)))
    member_ids = list(dict.fromkeys(member_ids))
    if manual:
        group_id = manual[0]["id"]
        policy_change = policy_id if sync and "security_policy" in spec.given and policy_id != (manual[0].get("securityPolicy") or {}).get("id") else None
        removals: list = []
        if sync and prune and "members" in spec.given:
            keep = set().union(*(found for _, found in candidates))
            removals = sorted(have - keep)
        parts = []
        if member_ids:
            parts.append(f"{_plural(len(member_ids), 'member')} to add")
        if policy_change:
            parts.append("Security Policy to change")
        if removals:
            emails = state.member_emails.get(group_id, {})
            parts.append(f"{_plural(len(removals), 'member')} to remove ({', '.join(emails.get(u, u) for u in removals)})")
        action = UPDATE if parts else EXISTS
        detail = "already exists; " + ("; ".join(parts) if parts else "no members to add")
        return Row(
            "group", spec.name, action, spec, detail, warnings, group_id, member_ids=member_ids,
            group_policy_id=policy_change, remove_member_ids=removals,
        )
    return Row("group", spec.name, CREATE, spec, _plural(len(member_ids), "member"), warnings, policy_id=policy_id, member_ids=member_ids)


def _plan_groups(specs: list, state: State, rows: list, sync: bool = False, prune: bool = False) -> dict:
    """Returns name -> True for groups this plan creates."""
    seen: dict = {}
    planned: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("group", spec, spec.problems))
            continue
        key = (spec.name, spec.type)
        if spec.type == "MANUAL" and key in seen:
            rows.append(_blocked("group", spec, [f"same name as {seen[key]}"]))
            continue
        seen[key] = spec.source
        row = _plan_group(spec, state, sync, prune)
        if row.action == CREATE:
            planned[spec.name] = True
        rows.append(row)
    return planned


def _grant_words(grants: list) -> str:
    """'2 groups', '1 service account', '1 group and 2 service accounts'."""
    groups = sum(1 for g in grants if g.kind == GROUP)
    accounts = len(grants) - groups
    parts = ([_plural(groups, "group")] if groups or not accounts else []) + ([_plural(accounts, "service account")] if accounts else [])
    return " and ".join(parts)


def _service_account_refusal(entry: Any) -> Optional[str]:
    """Why the API cannot give this entry to a service account (it takes a plain grant and nothing else), if it cannot."""
    wanted = []
    if entry.security_policy:
        wanted.append("its own Security Policy")
    if entry.access_policy:
        wanted.append("an access policy (auto-lock)")
    if entry.expires_at:
        wanted.append("an expiry")
    if entry.approval_mode and entry.approval_mode != "MANUAL":
        wanted.append(f"approval mode {entry.approval_mode}")
    if not wanted:
        return None
    return f"the API cannot give a service account {', '.join(wanted)}, and a plain grant would be wider than the file says"


def _plan_grants(spec: ResourceSpec, state: State, new_groups: dict, have: set, warnings: list, edges: Optional[dict] = None, new_accounts: Optional[dict] = None) -> tuple:
    """(grants to add, grants whose settings change). ``edges`` (what each principal has now) is only known for a sync."""
    grants = []
    updates = []
    for entry in spec.access:
        if entry.kind == SERVICE_ACCOUNT:
            found = state.service_accounts.get(entry.group, [])
            label = f"service account '{entry.group}'"
            if len(found) > 1:
                warnings.append(f"access for {label} not added: the tenant has {len(found)} service accounts with that name")
                continue
            if not found and entry.group not in (new_accounts or {}):
                warnings.append(f"access for {label} not added: no such service account in this tenant or in the file")
                continue
            refusal = _service_account_refusal(entry)
            if refusal:
                warnings.append(f"access for {label} not added: {refusal}")
                continue
            if not found:
                grants.append(Grant(entry.group, None, kind=SERVICE_ACCOUNT))  # made by this run; the grant follows it
            elif found[0]["id"] not in have:
                grants.append(Grant(entry.group, found[0]["id"], kind=SERVICE_ACCOUNT))
            continue
        found = state.groups.get(entry.group, [])
        if len(found) > 1:
            warnings.append(f"access for group '{entry.group}' not added: the tenant has {len(found)} groups with that name")
            continue
        if not found and entry.group not in new_groups:
            warnings.append(f"access for group '{entry.group}' not added: no such group in this tenant or in the file")
            continue
        policy_id, problem = _resolve_policy(state, entry.security_policy, f"group '{entry.group}'")
        if problem:
            warnings.append(f"access for group '{entry.group}' not added: {problem}")
            continue
        group_id = found[0]["id"] if found else None
        has_access = group_id is not None and group_id in have
        expired = bool(entry.expires_at and _expired(entry.expires_at))
        if has_access and edges is not None:
            settings, _, warning = grant_changes(entry, edges.get(group_id, {}), policy_id, expired)
            if warning:
                warnings.append(warning)
            if settings:
                updates.append(Grant(
                    entry.group, group_id, GROUP, settings.get("policy_id"), settings.get("access_policy"),
                    settings.get("approval_mode"), settings.get("expires_at"),
                ))
            continue
        if expired:
            warnings.append(f"access for group '{entry.group}' not added: it expired on {entry.expires_at}")
            continue
        if has_access:
            continue  # already has access; its existing settings are left as they are (unless --sync)
        grants.append(Grant(entry.group, group_id, GROUP, policy_id, entry.access_policy, entry.approval_mode, entry.expires_at))
    return grants, updates


def _extra_access(spec: ResourceSpec, state: State, edges: Optional[dict]) -> list:
    """Principals that have access now but are not named by any access entry in the file (every same-named one counts as named)."""
    named: set = set()
    for entry in spec.access:
        pool = state.groups if entry.kind == GROUP else state.service_accounts
        named |= {n["id"] for n in pool.get(entry.group, [])}
    return sorted(i for i in (edges or {}) if i not in named)


def _plan_approvers(spec: ResourceSpec, state: State, new_groups: dict, existing_id: Optional[str], sync: bool, prune: bool, warnings: list) -> tuple:
    """(approver group IDs or Refs to add, IDs to take out). An existing resource is only added to, unless ``sync`` and ``prune``."""
    wanted: list = []
    named: set = set()
    for name in spec.approver_groups:
        found = state.groups.get(name, [])
        named |= {g["id"] for g in found}
        if len(found) > 1:
            warnings.append(f"approver group '{name}' not added: the tenant has {len(found)} groups with that name")
        elif found:
            wanted.append(found[0]["id"])
        elif name in new_groups:
            wanted.append(Ref("group", name))
        else:
            warnings.append(f"approver group '{name}' not added: no such group in this tenant or in the file")
    have = state.resource_approvers.get(existing_id, set()) if existing_id else set()
    add = [g for g in wanted if isinstance(g, Ref) or g not in have]
    remove = sorted(have - named) if existing_id and sync and prune and "approvers" in spec.given else []
    return add, remove


def _plan_resources(
    specs: list, state: State, new_networks: dict, new_groups: dict, rows: list, sync: bool = False, prune: bool = False,
    new_accounts: Optional[dict] = None, new_gateways: Optional[dict] = None,
) -> None:
    seen: dict = {}
    for spec in specs:
        if spec.type not in RESOURCE_TYPES:
            rows.append(Row("resource", spec.name or "(no name)", SKIP, spec, f"{spec.type} resources are not imported"))
            continue
        if spec.problems:
            rows.append(_blocked("resource", spec, spec.problems))
            continue
        key = (spec.name, spec.network, spec.address)
        if key in seen:
            rows.append(_blocked("resource", spec, [f"same name, Remote Network and address as {seen[key]}, so the two cannot be told apart"]))
            continue
        seen[key] = spec.source

        problems: list = []
        networks = state.networks.get(spec.network, [])
        network_id = None
        if len(networks) > 1:
            problems.append(f"the tenant has {len(networks)} Remote Networks named '{spec.network}'")
        elif networks:
            network_id = networks[0]["id"]
        elif spec.network not in new_networks:
            problems.append(f"Remote Network '{spec.network}' does not exist in this tenant or in the file")
        policy_id, problem = _resolve_policy(state, spec.security_policy, "the resource's")
        if problem:
            problems.append(problem)
        gateway_id, problem = _resolve_gateway(spec, state, new_gateways)
        if problem:
            problems.append(problem)
        if problems:
            rows.append(_blocked("resource", spec, problems))
            continue

        existing = state.resources.get(key, [])
        if len(existing) > 1:
            rows.append(_blocked("resource", spec, [f"the tenant has {len(existing)} resources with this name, Remote Network and address, so the right one cannot be told"]))
            continue
        have_type = TYPENAMES.get((existing[0] if existing else {}).get("__typename"))
        if have_type and have_type != spec.type:
            rows.append(_blocked("resource", spec, [
                f"{TYPE_PHRASES[have_type]} with this name, Remote Network and address already exists, and the API cannot change a resource's type "
                f"(the file says it is {TYPE_PHRASES[spec.type]})"
            ]))
            continue
        warnings = list(spec.notes)
        have = state.resource_access.get(existing[0]["id"], set()) if existing else set()
        edges = state.grants.get(existing[0]["id"], {}) if existing and sync else None
        grants, updates = _plan_grants(spec, state, new_groups, have, warnings, edges, new_accounts)
        approvers_add, approvers_remove = _plan_approvers(spec, state, new_groups, existing[0]["id"] if existing else None, sync, prune, warnings)
        if existing:
            variables, words = resource_changes(spec, existing[0], policy_id, prune) if sync else ({}, [])
            if sync and spec.type != NETWORK_RESOURCE:
                more, more_words = gateway_resource_changes(spec, existing[0], gateway_id, prune)
                variables, words = {**variables, **more}, words + more_words
            removals = _extra_access(spec, state, edges) if sync and prune and "access" in spec.given else []
            parts = []
            if grants:
                parts.append(f"access to add for {_grant_words(grants)}")
            if words:
                parts.append("change " + ", ".join(words))
            if updates:
                parts.append(f"access settings to change for {_plural(len(updates), 'group')}")
            if approvers_add:
                parts.append(f"{_plural(len(approvers_add), 'approver group')} to add")
            if approvers_remove:
                parts.append(f"{_plural(len(approvers_remove), 'approver group')} to remove")
            if removals:
                names = [(edges.get(i) or {}).get("name") or i for i in removals]
                parts.append(f"access to remove for {_plural(len(removals), 'principal')} ({', '.join(names)})")
            action = UPDATE if parts else EXISTS
            detail = "already exists; " + ("; ".join(parts) if parts else "no access to add")
            rows.append(Row(
                "resource", spec.name, action, spec, detail, warnings, existing[0]["id"], grants=grants, network_id=network_id,
                resource_update=variables, grant_updates=updates, remove_access_ids=removals,
                approvers_add=approvers_add, approvers_remove=approvers_remove,
            ))
        else:
            kind = "" if spec.type == NETWORK_RESOURCE else f"{TYPE_WORDS[spec.type]} resource, "
            through = f" through Gateway {spec.gateway}" if spec.gateway else ""
            rows.append(Row(
                "resource", spec.name, CREATE, spec, f"{kind}in '{spec.network}'{through}, access for {_grant_words(grants)}", warnings,
                policy_id=policy_id, gateway_id=gateway_id, network_id=network_id, grants=grants, approvers_add=approvers_add,
            ))


def _plan_service_accounts(specs: list, state: State, rows: list) -> dict:
    """Returns name -> True for service accounts this plan creates. An existing one is left as it is."""
    seen: dict = {}
    planned: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("service account", spec, spec.problems))
            continue
        if spec.name in seen:
            rows.append(_blocked("service account", spec, [f"same name as {seen[spec.name]}"]))
            continue
        seen[spec.name] = spec.source
        found = state.service_accounts.get(spec.name, [])
        if len(found) > 1:
            rows.append(_blocked("service account", spec, [f"the tenant has {len(found)} service accounts with this name"]))
        elif found:
            rows.append(Row("service account", spec.name, EXISTS, spec, "already exists", existing_id=found[0]["id"]))
        else:
            planned[spec.name] = True
            rows.append(Row(
                "service account", spec.name, CREATE, spec, "new service account (without keys)",
                steps=[Step(w.CREATE_SERVICE_ACCOUNT, {"name": spec.name}, "serviceAccountCreate", remember=("service account", spec.name))],
            ))
    return planned


CA_CREATE = {
    "x509": (ca_queries.CREATE_X509_CA, "x509CertificateAuthorityCreate", "certificate"),
    "ssh": (ca_queries.CREATE_SSH_CA, "sshCertificateAuthorityCreate", "publicKey"),
}
CA_WORDS = {"x509": "X.509", "ssh": "SSH"}


def _plan_cas(specs: list, state: State, ca_files: Optional[CaFiles], rows: list) -> dict:
    """Returns normalised fingerprint -> (Ref, type) for the certificate authorities this plan creates.

    A backup holds a CA's name and fingerprint only, so a CA is made from a supplied file and only when the file's own
    fingerprint is the one the backup records. Nothing else is ever sent as a CA.
    """
    seen: dict = {}
    planned: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("certificate authority", spec, spec.problems))
            continue
        key = normalize(spec.fingerprint)
        if not key:
            rows.append(_blocked("certificate authority", spec, [
                "the file has no fingerprint for it, so a certificate file cannot be checked against it"]))
            continue
        if key in seen:
            rows.append(_blocked("certificate authority", spec, [f"same fingerprint as {seen[key]}"]))
            continue
        seen[key] = spec.source
        if "certificate authorities" in state.unreadable:
            rows.append(_blocked("certificate authority", spec, [
                f"the certificate authorities already in this tenant could not be read ({state.unreadable['certificate authorities']})"]))
            continue
        same = [c for c in state.cas if normalize(c["fingerprint"]) == key]
        if same:
            word = "" if same[0]["name"] == spec.name else f" as '{same[0]['name']}'"
            rows.append(Row("certificate authority", spec.name, EXISTS, spec, f"already exists{word}", existing_id=same[0]["id"]))
            continue
        named = [c for c in state.cas if c["name"] == spec.name]
        if named:
            rows.append(_blocked("certificate authority", spec, [
                f"this tenant already has a certificate authority named '{spec.name}' with a different fingerprint, and two of the same name "
                "could not be told apart (rename one, or put the right one in the file)"]))
            continue
        files = ca_files.match(spec.fingerprint, spec.type) if ca_files else []
        if not files:
            rows.append(Row(
                "certificate authority", spec.name, SKIP, spec,
                "not created: no supplied certificate file has this fingerprint (give --ca-files); only needed if a Gateway uses it",
            ))
            continue
        query, field_name, argument = CA_CREATE[spec.type]
        ref = Ref("ca", key)
        planned[key] = (ref, spec.type)
        rows.append(Row(
            "certificate authority", spec.name, CREATE, spec, f"{CA_WORDS[spec.type]}, from {files[0].path}",
            steps=[Step(query, {"name": spec.name, argument: files[0].content}, field_name, remember=("ca", key), expect_fingerprint=spec.fingerprint)],
        ))
    return planned


def _resolve_ca(ref: dict, kind: str, state: State, planned: dict) -> tuple:
    """(ID or Ref, problem) for the certificate authority a Gateway names, by fingerprint when it has one, otherwise by name."""
    label = f"{CA_WORDS[kind]} certificate authority '{ref.get('name') or ref.get('fingerprint')}'"
    if "certificate authorities" in state.unreadable:
        return None, f"the certificate authorities in this tenant could not be read ({state.unreadable['certificate authorities']})"
    key = normalize(ref.get("fingerprint"))
    if key:
        same = [c for c in state.cas if normalize(c["fingerprint"]) == key]
        if len(same) == 1:
            found = same[0]
            return (found["id"], None) if found["type"] == kind else (None, f"{label} is not an {CA_WORDS[kind]} one")
        if key in planned:
            made, made_kind = planned[key]
            return (made, None) if made_kind == kind else (None, f"{label} is not an {CA_WORDS[kind]} one")
        return None, (
            f"{label} is not in this tenant, and was not made from a supplied file (give --ca-files with its certificate or public key, "
            "and keep certificate-authorities.json beside the other files)"
        )
    named = [c for c in state.cas if c["name"] == ref.get("name") and c["type"] == kind]
    if len(named) == 1:
        return named[0]["id"], None
    if not named:
        return None, f"{label} does not exist in this tenant (create it with `tgcli ca create`)"
    return None, f"{len(named)} {CA_WORDS[kind]} certificate authorities in this tenant are named '{ref.get('name')}', so which one is meant cannot be told"


def _plan_gateways(specs: list, state: State, new_networks: dict, planned_cas: dict, rows: list) -> dict:
    """Returns address -> [(Remote Network, Ref, has an SSH CA)] for the Gateways this plan creates."""
    seen: dict = {}
    planned: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("gateway", spec, spec.problems))
            continue
        key = (spec.address, spec.network)
        if key in seen:
            rows.append(_blocked("gateway", spec, [f"same address and Remote Network as {seen[key]}"]))
            continue
        seen[key] = spec.source
        problems: list = []
        networks = state.networks.get(spec.network, [])
        network: Any = None
        if len(networks) > 1:
            problems.append(f"the tenant has {len(networks)} Remote Networks named '{spec.network}'")
        elif networks:
            network = networks[0]["id"]
        elif spec.network in new_networks:
            network = Ref("network", spec.network)
        else:
            problems.append(f"Remote Network '{spec.network}' does not exist in this tenant or in the file")
        here = [g for g in state.gateways.get(spec.address, []) if (g.get("remoteNetwork") or {}).get("name") == spec.network]
        if len(here) > 1:
            rows.append(_blocked("gateway", spec, [f"the tenant has {len(here)} Gateways with this address in '{spec.network}'"]))
            continue
        if here:
            rows.append(Row("gateway", spec.address, EXISTS, spec, f"already exists in '{spec.network}'", existing_id=here[0]["id"]))
            continue
        x509, problem = _resolve_ca(spec.x509_ca, "x509", state, planned_cas)
        if problem:
            problems.append(problem)
        ssh = None
        if spec.ssh_ca:
            ssh, problem = _resolve_ca(spec.ssh_ca, "ssh", state, planned_cas)
            if problem:
                problems.append(problem)
        if problems:
            rows.append(_blocked("gateway", spec, problems))
            continue
        variables = {"address": spec.address, "remoteNetworkId": network, "x509CAId": x509}
        if ssh:
            variables["sshCAId"] = ssh
        handle = Ref("gateway", f"{spec.address} in {spec.network}")
        planned.setdefault(spec.address, []).append((spec.network, handle, ssh is not None))
        rows.append(Row(
            "gateway", spec.address, CREATE, spec, f"in '{spec.network}'" + (", with an SSH certificate authority" if ssh else ""),
            ["this registers the Gateway in the tenant; the Gateway itself still has to be deployed, with its own keys"],
            steps=[Step(w.CREATE_GATEWAY, variables, "gatewayCreate", remember=("gateway", handle.name))],
        ))
    return planned


def _plan_dns_profiles(specs: list, state: State, new_groups: dict, rows: list) -> None:
    """Creates the DNS profiles the tenant does not have, with their settings and the groups they apply to. An existing one is left as it is."""
    seen: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("dns profile", spec, spec.problems))
            continue
        if spec.name in seen:
            rows.append(_blocked("dns profile", spec, [f"same name as {seen[spec.name]}"]))
            continue
        seen[spec.name] = spec.source
        if "DNS profiles" in state.unreadable:
            rows.append(_blocked("dns profile", spec, [f"the DNS profiles already in this tenant could not be read ({state.unreadable['DNS profiles']})"]))
            continue
        found = state.dns_profiles.get(spec.name, [])
        if len(found) > 1:
            rows.append(_blocked("dns profile", spec, [f"the tenant has {len(found)} DNS profiles with this name"]))
            continue
        if found:
            rows.append(Row("dns profile", spec.name, EXISTS, spec, "already exists; its settings are left as they are", existing_id=found[0]["id"]))
            continue
        warnings: list = []
        groups: list = []
        for name in spec.groups:
            matches = state.groups.get(name, [])
            if len(matches) > 1:
                warnings.append(f"group '{name}' not put on the profile: the tenant has {len(matches)} groups with that name")
            elif matches:
                groups.append(matches[0]["id"])
            elif name in new_groups:
                groups.append(Ref("group", name))
            else:
                warnings.append(f"group '{name}' not put on the profile: no such group in this tenant or in the file")
        variables: dict = {}
        words: list = []
        for key, value, word in (
            ("priority", spec.priority, "priority"), ("fallbackMethod", spec.fallback_method, "fallback method"),
            ("allowedDomains", spec.allowed_domains or None, "allowed domains"), ("deniedDomains", spec.denied_domains or None, "denied domains"),
        ):
            if value is not None:
                variables[key] = value
                words.append(word)
        for key, settings in spec.categories.items():
            variables[key] = settings
            words.append(key.replace("CategoryConfig", " categories"))
        if groups:
            variables["groups"] = groups
            words.append(_plural(len(groups), "group"))
        handle = Ref("dns profile", spec.name)
        steps = [Step(w.CREATE_DNS_PROFILE, {"name": spec.name}, "dnsFilteringProfileCreate", remember=("dns profile", spec.name))]
        if variables:
            steps.append(Step(w.UPDATE_DNS_PROFILE, {"id": handle, **variables}, "dnsFilteringProfileUpdate"))
        rows.append(Row("dns profile", spec.name, CREATE, spec, ", ".join(words) if words else "default settings", warnings, steps=steps))


def _plan_devices(specs: list, state: State, rows: list) -> None:
    seen: dict = {}
    for spec in specs:
        if spec.problems:
            rows.append(_blocked("device", spec, spec.problems))
            continue
        key = spec.serial.lower()
        if key in seen:
            rows.append(_blocked("device", spec, [f"same serial number as {seen[key]}"]))
            continue
        seen[key] = spec.source
        found = state.devices.get(key, [])
        live = [d for d in found if d["activeState"] != "ARCHIVED"]
        archived = len(found) - len(live)
        note = f"; {_plural(archived, 'archived device')} ignored" if archived and live else ""
        if not live:
            why = "only archived devices have this serial number" if found else "no device with this serial number has registered in this tenant yet"
            rows.append(Row("device", spec.serial, SKIP, spec, f"{why}; to trust a serial number ahead of time, use `tgcli device snumber add`"))
            continue
        owners = {(d.get("user") or {}).get("email") for d in live}
        if spec.trusted and len(owners) > 1:
            rows.append(_blocked("device", spec, [
                f"{_plural(len(live), 'device')} belonging to {len(owners)} different users have this serial number, and trusting by serial "
                "is only done for one user's devices; use `tgcli device updateTrust -i` for the one you mean"
            ]))
            continue
        todo = [d["id"] for d in live if d["isTrusted"] != spec.trusted]
        word = "trusted" if spec.trusted else "untrusted"
        if todo:
            rows.append(Row("device", spec.serial, UPDATE, spec, f"make {_plural(len(todo), 'device')} {word}{note}", device_ids=todo))
        else:
            rows.append(Row("device", spec.serial, EXISTS, spec, f"already {word} ({_plural(len(live), 'device')}){note}"))


def build_plan(specs: Specs, state: State, sync: bool = False, prune: bool = False, ca_files: Optional[CaFiles] = None) -> list:
    """Every row of the file, as a Row, in the order they are applied: networks, groups, service accounts, certificate authorities,
    Gateways, resources, DNS profiles, then devices.

    ``sync`` also brings existing groups and resources in line with what the file states; ``prune`` (with ``sync``) also
    removes the members, access and tags the file leaves out. ``state`` must have been read with ``sync`` too.
    ``ca_files`` are the certificate files a certificate authority is made from.
    """
    rows: list = []
    new_networks = _plan_networks(specs.networks, state, rows)
    new_groups = _plan_groups(specs.groups, state, rows, sync, prune)
    new_accounts = _plan_service_accounts(specs.service_accounts, state, rows)
    planned_cas = _plan_cas(specs.certificate_authorities, state, ca_files, rows)
    new_gateways = _plan_gateways(specs.gateways, state, new_networks, planned_cas, rows)
    _plan_resources(specs.resources, state, new_networks, new_groups, rows, sync, prune, new_accounts, new_gateways)
    _plan_dns_profiles(specs.dns_profiles, state, new_groups, rows)
    _plan_devices(specs.devices, state, rows)
    return rows
