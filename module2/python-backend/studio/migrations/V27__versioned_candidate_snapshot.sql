ALTER TABLE studio_change_set ADD COLUMN snapshot_version smallint NOT NULL DEFAULT 1
 CHECK (snapshot_version IN (1,2));
