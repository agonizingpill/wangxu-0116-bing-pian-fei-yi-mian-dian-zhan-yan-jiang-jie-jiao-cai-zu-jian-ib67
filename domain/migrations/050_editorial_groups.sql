-- Editorial equivalence groupings merge or split excerpts that describe the
-- same craft move at the same teaching phase. Revisions switch atomically at
-- effective_at; every revision keeps its full group membership history so a
-- historical sighting can always be mapped through its original excerpt.
CREATE TABLE editorial_revision (
    craft TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    state TEXT NOT NULL CHECK(state IN('draft','active')),
    effective_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(craft,revision)
);
CREATE TABLE equivalence_group (
    craft TEXT NOT NULL,
    revision INTEGER NOT NULL,
    phase TEXT NOT NULL CHECK(phase IN('setup','motion','cleanup')),
    grp TEXT NOT NULL,
    excerpt TEXT NOT NULL REFERENCES excerpts(code),
    PRIMARY KEY(craft,revision,grp,excerpt),
    FOREIGN KEY(craft,revision) REFERENCES editorial_revision(craft,revision)
);
CREATE INDEX equivalence_excerpt_lookup ON equivalence_group(craft,revision,excerpt);
-- A pack candidate remembers the equivalence group and score it was issued with.
ALTER TABLE candidates ADD COLUMN grp TEXT;
-- A frozen sample keeps the group the original excerpt belonged to at its cutoff.
ALTER TABLE evidence_rows ADD COLUMN grp TEXT;
