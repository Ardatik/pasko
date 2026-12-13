-- Private, disposable test database only. Not a migration for backed_service.
PRAGMA foreign_keys = ON;
CREATE TABLE publication_source (
    diagnosis_id TEXT PRIMARY KEY NOT NULL, process_id TEXT UNIQUE NOT NULL,
    owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, revision INTEGER NOT NULL,
    proposal_id TEXT NOT NULL, stage TEXT NOT NULL, selected_prd_id TEXT
);
CREATE TABLE publication_prd (
    prd_id TEXT PRIMARY KEY NOT NULL, diagnosis_id TEXT NOT NULL REFERENCES publication_source,
    proposal_id TEXT NOT NULL, brief TEXT NOT NULL, fragment_xml TEXT NOT NULL,
    reviewed INTEGER NOT NULL DEFAULT 0 CHECK(reviewed IN (0,1))
);
CREATE TABLE published_task (
    task_id TEXT PRIMARY KEY NOT NULL, diagnosis_id TEXT UNIQUE NOT NULL REFERENCES publication_source,
    prd_id TEXT NOT NULL REFERENCES publication_prd, brief TEXT NOT NULL, fragment_xml TEXT NOT NULL,
    published_at TEXT NOT NULL, task_revision INTEGER NOT NULL, state TEXT NOT NULL,
    samples_status TEXT NOT NULL, sandbox_status TEXT NOT NULL
);
CREATE TABLE sandbox_registration (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES published_task, delivered_at TEXT
);
CREATE TABLE publication_receipt (
    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL, command_key TEXT NOT NULL,
    diagnosis_id TEXT NOT NULL REFERENCES publication_source, intent TEXT NOT NULL,
    http_status INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(user_id, workspace_id, command_key)
);
