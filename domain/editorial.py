"""Editorial equivalence revisions that merge or split same-craft same-phase excerpts.

A revision is authored as a *draft* describing the complete group partition for
one craft and phase, then activated at a single ``effective_at`` instant. The
switch is atomic: packs keep scoring with the previous grouping until that
instant, and later scoring (including late-arriving signatures) maps each
original excerpt through the grouping in force at the scoring cutoff.
"""
from domain import manuals, parse
from runtime.errors import BusinessError


def _revision_row(conn, craft, revision):
    return conn.execute(
        "SELECT * FROM editorial_revision WHERE craft=? AND revision=?", (craft, revision),
    ).fetchone()


def latest_revision(conn, craft):
    """Highest revision number for a craft, or 0 (singleton baseline)."""
    row = conn.execute(
        "SELECT max(revision) AS r FROM editorial_revision WHERE craft=?", (craft,),
    ).fetchone()
    return row["r"] or 0


def active_revision(conn, craft, at):
    """Revision in force at instant ``at``; 0 means the singleton baseline."""
    parse.stamp(at)
    row = conn.execute(
        "SELECT max(revision) AS r FROM editorial_revision "
        "WHERE craft=? AND state='active' AND effective_at<=?", (craft, at),
    ).fetchone()
    return row["r"] or 0


def require_draft(conn, craft, revision):
    row = _revision_row(conn, craft, revision)
    if row is None:
        raise BusinessError("Unknown editorial revision", 404)
    if row["state"] != "draft":
        raise BusinessError("Editorial revision is not open for editing")
    return row


def _check_phase_partition(conn, craft, phase, members, *, merge):
    """Validate that members form a legal partition against the prior revision."""
    if not members:
        raise BusinessError("An equivalence group needs at least one excerpt", 400)
    seen = set()
    for excerpt in members:
        parse.code(excerpt, "excerpt")
        if excerpt in seen:
            raise BusinessError("An excerpt can only appear once in an equivalence group", 400)
        seen.add(excerpt)
        item = manuals.fragment(conn, excerpt)
        if item["craft"] != craft or item["kind"] != phase:
            raise BusinessError("Grouped excerpts must share the craft and teaching phase")
    if merge and len(members) < 2:
        raise BusinessError("A merge needs at least two equivalent excerpts", 400)


def _new_revision(conn, craft, created):
    revision = latest_revision(conn, craft) + 1
    conn.execute(
        "INSERT INTO editorial_revision VALUES(?,?,'draft',?,?)",
        (craft, revision, None, created),
    )
    return revision


def _copy_prior_revision(conn, craft, new_revision):
    """Carry forward every group from the previous revision as the draft basis."""
    prior = latest_revision(conn, craft) - 1
    if prior <= 0:
        return
    conn.execute(
        "INSERT INTO equivalence_group(craft,revision,phase,grp,excerpt) "
        "SELECT craft,?,phase,grp,excerpt FROM equivalence_group WHERE craft=? AND revision=?",
        (new_revision, craft, prior),
    )


def _draft_partition(conn, craft, revision):
    return conn.execute(
        "SELECT phase,grp,excerpt FROM equivalence_group WHERE craft=? AND revision=? ORDER BY phase,grp,excerpt",
        (craft, revision),
    ).fetchall()


def merge(conn, body, _role):
    craft = parse.code(body["craft"], "craft identifier")
    phase = body["phase"]
    if phase not in manuals.PARTS:
        raise BusinessError("Invalid excerpt teaching phase", 400)
    group = parse.code(body["group"], "equivalence group")
    members = body["excerpts"]
    if not isinstance(members, list):
        raise BusinessError("Equivalence members must be a list", 400)
    _check_phase_partition(conn, craft, phase, members, merge=True)
    created = parse.stamp(body["created_at"])
    revision = _new_revision(conn, craft, body["created_at"])
    _copy_prior_revision(conn, craft, revision)
    # A merge removes the affected excerpts from their prior groups and places
    # them together. Unrelated groups in the same phase stay untouched.
    conn.execute(
        "DELETE FROM equivalence_group WHERE craft=? AND revision=? AND phase=? AND excerpt IN (%s)"
        % ",".join("?" for _ in members),
        (craft, revision, phase, *members),
    )
    conn.executemany(
        "INSERT INTO equivalence_group VALUES(?,?,?,?,?)",
        [(craft, revision, phase, group, excerpt) for excerpt in members],
    )
    return inspect_revision(conn, {"craft": craft, "revision": revision}, _role)


def split(conn, body, _role):
    craft = parse.code(body["craft"], "craft identifier")
    phase = body["phase"]
    if phase not in manuals.PARTS:
        raise BusinessError("Invalid excerpt teaching phase", 400)
    created = parse.stamp(body["created_at"])
    groups = body["groups"]
    if not isinstance(groups, list) or not groups:
        raise BusinessError("A split needs the replacement group partition", 400)
    if latest_revision(conn, craft) == 0:
        # Baseline groups are singletons named after the excerpt; a baseline split
        # would be a no-op, so the first editorial change must be a merge.
        raise BusinessError("Nothing to split before the first equivalence merge")
    parsed = []
    touched = set()
    group_names = set()
    for entry in groups:
        name = parse.code(entry["group"], "equivalence group")
        if name in group_names:
            raise BusinessError("Replacement group codes must be distinct", 400)
        group_names.add(name)
        members = entry["excerpts"]
        if not isinstance(members, list):
            raise BusinessError("Equivalence members must be a list", 400)
        _check_phase_partition(conn, craft, phase, members, merge=False)
        for excerpt in members:
            if excerpt in touched:
                raise BusinessError("Split groups must not overlap on an excerpt", 400)
            touched.add(excerpt)
        parsed.append((name, members))
    # The replacement partition must cover exactly one prior group, so no excerpt
    # is left orphaned and no unrelated group is silently rewritten.
    prior_revision = latest_revision(conn, craft)
    prior_rows = conn.execute(
        "SELECT grp,excerpt FROM equivalence_group WHERE craft=? AND revision=? AND phase=?",
        (craft, prior_revision, phase),
    ).fetchall()
    prior_by_excerpt = {row["excerpt"]: row["grp"] for row in prior_rows}
    unknown = touched - set(prior_by_excerpt)
    if unknown:
        raise BusinessError("Split references excerpts absent from the current grouping")
    covered_groups = {prior_by_excerpt[excerpt] for excerpt in touched}
    if len(covered_groups) != 1:
        raise BusinessError("A split must re-partition exactly one existing equivalence group")
    target_group = next(iter(covered_groups))
    prior_members = {excerpt for excerpt, grp in prior_by_excerpt.items() if grp == target_group}
    if touched != prior_members:
        raise BusinessError("A split must cover every excerpt of the group it replaces")
    revision = _new_revision(conn, craft, body["created_at"])
    _copy_prior_revision(conn, craft, revision)
    placeholders = ",".join("?" for _ in touched)
    conn.execute(
        f"DELETE FROM equivalence_group WHERE craft=? AND revision=? AND phase=? AND excerpt IN ({placeholders})",
        (craft, revision, phase, *sorted(touched)),
    )
    for name, members in parsed:
        conn.executemany(
            "INSERT INTO equivalence_group VALUES(?,?,?,?,?)",
            [(craft, revision, phase, name, excerpt) for excerpt in members],
        )
    return inspect_revision(conn, {"craft": craft, "revision": revision}, _role)


def activate(conn, body, _role):
    craft = parse.code(body["craft"], "craft identifier")
    revision = parse.integer(body["revision"], "editorial revision", 1, 10**6)
    require_draft(conn, craft, revision)
    effective = body["effective_at"]
    parse.stamp(effective)
    # Revisions take effect in order; a new one cannot be backdated before the
    # most recent switch, otherwise historical scoring would change retroactively.
    latest_active = conn.execute(
        "SELECT max(effective_at) AS latest FROM editorial_revision "
        "WHERE craft=? AND state='active'", (craft,),
    ).fetchone()
    if latest_active["latest"] is not None and effective <= latest_active["latest"]:
        raise BusinessError("Activation must advance beyond the grouping already in force then")
    conn.execute(
        "UPDATE editorial_revision SET state='active',effective_at=? WHERE craft=? AND revision=?",
        (effective, craft, revision),
    )
    return inspect_revision(conn, {"craft": craft, "revision": revision}, _role)


def group_of(conn, craft, revision, excerpt):
    """Group code for an excerpt under a revision; singleton baseline is the excerpt."""
    if revision == 0:
        return excerpt
    row = conn.execute(
        "SELECT grp FROM equivalence_group WHERE craft=? AND revision=? AND excerpt=?",
        (craft, revision, excerpt),
    ).fetchone()
    if row is None:
        # An excerpt catalogued after the revision was authored stands alone.
        return excerpt
    return row["grp"]


def inspect_revision(conn, body, _role):
    craft = parse.code(body["craft"], "craft identifier")
    revision = parse.integer(body["revision"], "editorial revision", 0, 10**6)
    if revision == 0:
        return {"craft": craft, "revision": 0, "state": "active", "effective_at": None, "groups": []}
    record = parse.lookup(
        conn.execute(
            "SELECT * FROM editorial_revision WHERE craft=? AND revision=?", (craft, revision),
        ),
        "editorial revision",
    )
    groups = {}
    for row in _draft_partition(conn, craft, revision):
        groups.setdefault(row["phase"], {}).setdefault(row["grp"], []).append(row["excerpt"])
    ordered = [
        {"phase": phase, "group": grp, "excerpts": sorted(members)}
        for phase in sorted(groups)
        for grp, members in sorted(groups[phase].items())
    ]
    return {
        "craft": craft,
        "revision": revision,
        "state": record["state"],
        "effective_at": record["effective_at"],
        "groups": ordered,
    }
