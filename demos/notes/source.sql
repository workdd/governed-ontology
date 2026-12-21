-- Synthetic notes of a small reading group, for the governed-ontology RAG example. All data is made up.
-- A note belongs to one team, or to nobody when it is shared with every member.
-- A passage is a retrieval chunk of a note. It has no access column of its own: it takes its note's.
CREATE SCHEMA IF NOT EXISTS notes;

CREATE TABLE notes.team    (slug text PRIMARY KEY, name text NOT NULL);
CREATE TABLE notes.note    (id int PRIMARY KEY,
                            team text REFERENCES notes.team(slug),   -- NULL: shared with every member
                            title text NOT NULL,
                            updated_at timestamptz NOT NULL);
-- No foreign key on purpose: `init --infer` finds passage.note_id -> note.id from the name and the values.
CREATE TABLE notes.passage (id int PRIMARY KEY,
                            note_id int NOT NULL,
                            position int NOT NULL,
                            body text NOT NULL);

INSERT INTO notes.team VALUES ('atlas', 'Atlas'), ('beacon', 'Beacon');
INSERT INTO notes.note VALUES
  (1, 'atlas',  'Tide tables, draft',          '2025-12-10Z'),
  (2, 'atlas',  'Field trip budget',           '2025-12-12Z'),
  (3, 'beacon', 'Lighthouse lens notes',       '2025-12-14Z'),
  (4, NULL,     'Reading list for the winter', '2025-12-20Z');
INSERT INTO notes.passage VALUES
  (10, 1, 1, 'Spring tides peak two days after the full moon.'),
  (11, 1, 2, 'Neap tides fall near the quarter moons.'),
  (20, 2, 1, 'The bus to the coast costs 40 per person.'),
  (21, 2, 2, 'We keep 15 percent of the budget for the tide gauge.'),
  (30, 3, 1, 'A Fresnel lens bends light with concentric rings.'),
  (31, 3, 2, 'The lamp turns once every 20 seconds.'),
  (40, 4, 1, 'Start with a short history of the tide.'),
  (41, 4, 2, 'Then a book on how lighthouses were built.');

-- Roles: one reader role for every member, one role per team for the row ACL.
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['member', 'team_atlas', 'team_beacon', 'graph_admin', 'ontology_owner'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN EXECUTE format('CREATE ROLE %I NOLOGIN', r); END IF;
  END LOOP;
END $$;

GRANT USAGE ON SCHEMA notes TO member;
GRANT SELECT ON notes.team, notes.note, notes.passage TO member;
